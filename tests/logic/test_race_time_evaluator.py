"""Race-time estimator evidence and backtest tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from logic.race_time_evaluator import RaceEffort, RaceTimeEvaluator, race_efforts_from_workouts
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from tools import evaluate_race_times


def _effort(
    *,
    distance_m: float,
    duration_s: float,
    start: datetime,
    gps_coverage: float = 1.0,
    elevation_gain_m: float | None = None,
    temperature_c: float | None = None,
    humidity_pct: float | None = None,
    end: datetime | None = None,
    average_hr_bpm: float | None = None,
    maximum_hr_bpm: float | None = None,
) -> RaceEffort:
    return RaceEffort(
        distance_m=distance_m,
        duration_s=duration_s,
        start=start,
        gps_coverage=gps_coverage,
        elevation_gain_m=elevation_gain_m,
        temperature_c=temperature_c,
        humidity_pct=humidity_pct,
        end=end if end is not None else start + timedelta(seconds=duration_s),
        average_hr_bpm=average_hr_bpm,
        maximum_hr_bpm=maximum_hr_bpm,
    )


def _heart_rate_efforts(evaluation_date: datetime) -> list[RaceEffort]:
    return [
        _effort(
            distance_m=distance,
            duration_s=distance / speed,
            start=evaluation_date - timedelta(days=days),
            average_hr_bpm=heart_rate,
            maximum_hr_bpm=maximum_hr,
        )
        for distance, speed, heart_rate, maximum_hr, days in (
            (5000, 2.5, 120, 175, 3),
            (8000, 3.0, 140, 180, 2),
            (12000, 3.5, 160, 178, 1),
        )
    ]


@pytest.mark.parametrize("target_m", [5000, 10000, 21097, 42195])
def test_target_distances_return_estimates_with_conservative_evidence(
    target_m: int,
) -> None:
    """Each target needs three efforts, with one at least half the target distance."""
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    near_target_m = max(target_m * 0.5, 5000)
    far_enough_m = max(target_m * 0.75, 8000)
    efforts = [
        _effort(
            distance_m=5000,
            duration_s=1500,
            start=evaluation_date - timedelta(days=30),
        ),
        _effort(
            distance_m=near_target_m,
            duration_s=near_target_m * 0.32,
            start=evaluation_date - timedelta(days=60),
        ),
        _effort(
            distance_m=far_enough_m,
            duration_s=far_enough_m * 0.32,
            start=evaluation_date - timedelta(days=80),
        ),
    ]

    report = RaceTimeEvaluator().evaluate(efforts, target_m, evaluation_date)

    assert report.status == "sufficient"
    assert report.evidence_count == 3
    assert set(report.estimates) == {
        "recent_pace_baseline",
        "linear_pace",
        "riegel",
        "vdot",
    }
    assert all(estimate.predicted_seconds > 0 for estimate in report.estimates.values())


def test_heart_rate_candidate_uses_recent_observed_max_and_band_midpoint() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    report = RaceTimeEvaluator().evaluate(
        _heart_rate_efforts(evaluation_date), 5000, evaluation_date
    )

    estimate = report.estimates["heart_rate"]
    expected_speed = -0.5 + 0.025 * (180 * 0.975)
    assert estimate.predicted_seconds == pytest.approx(5000 / expected_speed)
    assert estimate.extrapolated


def test_heart_rate_candidate_uses_race_band_for_actual_distance() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    report = RaceTimeEvaluator().evaluate(
        _heart_rate_efforts(evaluation_date), 4800, evaluation_date
    )

    expected_speed = -0.5 + 0.025 * (180 * 0.975)
    assert report.estimates["heart_rate"].predicted_seconds == pytest.approx(4800 / expected_speed)


def test_heart_rate_candidate_is_unavailable_without_recent_workout_maximum() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = _heart_rate_efforts(evaluation_date)
    efforts = [replace(effort, maximum_hr_bpm=None) for effort in efforts]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date)

    assert "heart_rate" not in report.estimates
    assert "heart_rate" in report.unavailable_estimates
    assert "preceding 180 days" in report.unavailable_estimates["heart_rate"]


def test_heart_rate_maximum_uses_completed_stats_without_gps_coverage() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = _heart_rate_efforts(evaluation_date)
    no_route = _effort(
        distance_m=5000,
        duration_s=1500,
        start=evaluation_date - timedelta(hours=12),
        gps_coverage=0,
        maximum_hr_bpm=190,
    )

    estimate = (
        RaceTimeEvaluator()
        .evaluate([*efforts, no_route], 5000, evaluation_date)
        .estimates["heart_rate"]
    )
    expected_speed = -0.5 + 0.025 * (190 * 0.975)

    assert estimate.predicted_seconds == pytest.approx(5000 / expected_speed)


def test_heart_rate_maximum_uses_only_completed_workouts_in_lookback() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    recent = [
        replace(effort, maximum_hr_bpm=None) for effort in _heart_rate_efforts(evaluation_date)
    ]
    stale = _effort(
        distance_m=5000,
        duration_s=1500,
        start=evaluation_date - timedelta(days=182),
        average_hr_bpm=150,
        maximum_hr_bpm=220,
    )

    report = RaceTimeEvaluator().evaluate([*recent, stale], 5000, evaluation_date)

    assert "heart_rate" not in report.estimates
    assert "heart_rate" in report.unavailable_estimates


def test_heart_rate_backtest_excludes_target_maximum_from_calibration() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    prior = _heart_rate_efforts(target_start)
    target = _effort(
        distance_m=4800,
        duration_s=1200,
        start=target_start,
        average_hr_bpm=190,
        maximum_hr_bpm=250,
    )

    case = next(
        case
        for case in RaceTimeEvaluator().backtest([*prior, target])
        if case.target_date == target_start and case.target_distance_m == 5000
    )
    expected = RaceTimeEvaluator().evaluate(prior, 4800, target_start)

    assert case.estimates["heart_rate"] == expected.estimates["heart_rate"]


def test_heart_rate_requires_configured_distance_band_and_sufficient_hr_distance() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = _heart_rate_efforts(evaluation_date)
    evaluator = RaceTimeEvaluator()

    custom = evaluator.evaluate(efforts, 15000, evaluation_date)
    short_hr_efforts = [replace(effort, distance_m=2000) for effort in efforts]
    long_without_hr = _effort(
        distance_m=12000,
        duration_s=4000,
        start=evaluation_date - timedelta(days=4),
        maximum_hr_bpm=180,
    )
    insufficient = evaluator.evaluate([*short_hr_efforts, long_without_hr], 10000, evaluation_date)

    assert "No heart-rate target band" in custom.unavailable_estimates["heart_rate"]
    assert "insufficient distance" in insufficient.unavailable_estimates["heart_rate"]


@pytest.mark.parametrize(
    ("heart_rates", "reason"),
    [
        ((140, 140, 140), "does not vary enough"),
        ((160, 140, 120), "do not have a positive relationship"),
    ],
)
def test_heart_rate_rejects_invalid_speed_relationship(
    heart_rates: tuple[int, int, int], reason: str
) -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        replace(effort, average_hr_bpm=heart_rate)
        for effort, heart_rate in zip(
            _heart_rate_efforts(evaluation_date), heart_rates, strict=True
        )
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date)

    assert "heart_rate" not in report.estimates
    assert reason in report.unavailable_estimates["heart_rate"]


def test_heart_rate_rejects_nonpositive_extrapolated_speed() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        replace(effort, average_hr_bpm=heart_rate, maximum_hr_bpm=40)
        for effort, heart_rate in zip(
            _heart_rate_efforts(evaluation_date), (150, 170, 190), strict=True
        )
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date)

    assert "heart_rate" not in report.estimates
    assert "non-positive prediction" in report.unavailable_estimates["heart_rate"]


def test_elevation_adjustment_rejects_nonpositive_flat_duration() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=5000,
            duration_s=2 * (1000 + i * 10) - 100,
            elevation_gain_m=1000 + i * 10,
            start=evaluation_date - timedelta(days=i + 1),
        )
        for i in range(24)
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date, 100)

    assert report.estimates
    assert report.elevation is not None
    assert report.elevation.status == "unavailable"
    assert "flat duration is non-positive" in report.elevation.reason


def test_missing_stale_and_insufficient_evidence_are_rejected() -> None:
    """Missing and low-count evidence must produce insufficient status."""
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    historical = [
        _effort(
            distance_m=5000,
            duration_s=1500,
            start=evaluation_date - timedelta(days=365),
        ),
        _effort(
            distance_m=8000,
            duration_s=2520,
            start=evaluation_date - timedelta(days=730),
        ),
        _effort(
            distance_m=12000,
            duration_s=3900,
            start=evaluation_date - timedelta(days=1095),
        ),
    ]

    assert RaceTimeEvaluator().evaluate(historical, 10000, evaluation_date).status == "sufficient"
    assert (
        RaceTimeEvaluator()
        .evaluate(
            historical[:2],
            10000,
            evaluation_date,
        )
        .status
        == "insufficient"
    )


def test_one_comparable_gps_effort_is_sufficient_but_two_are_not() -> None:
    """A single in-band, GPS-covered effort qualifies; generic sparse evidence does not."""
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    one_effort = [
        _effort(
            distance_m=10000,
            duration_s=3000,
            start=evaluation_date - timedelta(days=400),
            gps_coverage=0.95,
        )
    ]
    low_coverage = [
        _effort(
            distance_m=10000,
            duration_s=3000,
            start=evaluation_date - timedelta(days=400),
            gps_coverage=0.79,
        )
    ]

    report = RaceTimeEvaluator().evaluate(one_effort, 10000, evaluation_date)

    assert report.status == "sufficient"
    assert report.evidence_count == 1
    assert (
        RaceTimeEvaluator().evaluate(low_coverage, 10000, evaluation_date).status == "insufficient"
    )
    assert (
        RaceTimeEvaluator()
        .evaluate(
            [],
            10000,
            evaluation_date,
        )
        .status
        == "insufficient"
    )


def test_gps_interruption_reduces_evidence_and_not_extrapolation() -> None:
    """Efforts below minimum GPS coverage are excluded before distance extrapolation."""
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=21000,
            duration_s=10000,
            start=evaluation_date - timedelta(days=10),
        ),
        _effort(
            distance_m=5000,
            duration_s=1500,
            start=evaluation_date - timedelta(days=20),
            gps_coverage=0.79,
        ),
        _effort(
            distance_m=21000,
            duration_s=9900,
            start=evaluation_date - timedelta(days=30),
        ),
        _effort(
            distance_m=21000,
            duration_s=9800,
            start=evaluation_date - timedelta(days=40),
        ),
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 42195, evaluation_date)

    assert report.status == "insufficient"
    assert report.evidence_count == 3
    assert any("distance evidence" in reason for reason in report.limitations)


def test_backtest_uses_only_information_available_before_target() -> None:
    """A later target effort must never be visible to a historical estimate."""
    evaluator = RaceTimeEvaluator()
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    prior = [
        _effort(
            distance_m=5000,
            duration_s=1500,
            start=evaluation_date - timedelta(days=30),
        ),
        _effort(
            distance_m=8000,
            duration_s=2520,
            start=evaluation_date - timedelta(days=20),
        ),
        _effort(
            distance_m=12000,
            duration_s=3900,
            start=evaluation_date - timedelta(days=10),
        ),
    ]
    target = _effort(
        distance_m=10000,
        duration_s=3000,
        start=evaluation_date,
    )
    future = _effort(
        distance_m=10000,
        duration_s=100,
        start=evaluation_date + timedelta(days=30),
    )

    cases = evaluator.backtest([*prior, target, future])
    first_target_case = next(case for case in cases if case.target_date == evaluation_date)
    manual = evaluator.evaluate(prior, 10000, evaluation_date)

    assert first_target_case.status == "sufficient"
    assert first_target_case.evidence_count == manual.evidence_count
    assert first_target_case.estimates == manual.estimates


def test_backtest_predicts_actual_target_distance() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    prior = [
        _effort(distance_m=5000, duration_s=1500, start=target_start - timedelta(days=30)),
        _effort(distance_m=8000, duration_s=2400, start=target_start - timedelta(days=20)),
        _effort(distance_m=12000, duration_s=3600, start=target_start - timedelta(days=10)),
    ]
    target = _effort(distance_m=4000, duration_s=1200, start=target_start)
    evaluator = RaceTimeEvaluator()

    case = next(
        case
        for case in evaluator.backtest([*prior, target])
        if case.target_date == target_start and case.target_distance_m == 5000
    )
    expected = evaluator.evaluate(prior, target.distance_m, target_start)

    assert case.actual_distance_m == pytest.approx(4000)
    assert case.estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(1200)
    assert case.estimates == expected.estimates


def test_backtest_uses_band_relative_to_actual_distance_for_single_effort() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    prior = _effort(distance_m=4800, duration_s=1440, start=target_start - timedelta(days=1))
    target = _effort(distance_m=4100, duration_s=1230, start=target_start)

    case = next(
        case
        for case in RaceTimeEvaluator().backtest([prior, target])
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert case.status == "sufficient"
    assert case.evidence_count == 1
    assert case.estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(1230)


def test_backtest_excludes_efforts_not_finished_before_target() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    prior = _effort(distance_m=5000, duration_s=1500, start=target_start - timedelta(days=1))
    overlapping = _effort(
        distance_m=5000,
        duration_s=1200,
        start=target_start - timedelta(minutes=5),
        end=target_start + timedelta(minutes=15),
    )
    target = _effort(distance_m=5000, duration_s=1500, start=target_start)

    case = next(
        case
        for case in RaceTimeEvaluator().backtest([prior, overlapping, target])
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert case.evidence_count == 1
    assert case.status == "sufficient"
    assert case.estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(1500)


def test_backtest_excludes_unknown_end_time() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    unknown_end = RaceEffort(
        distance_m=5000, duration_s=1500, start=target_start - timedelta(days=1)
    )
    target = _effort(distance_m=5000, duration_s=1500, start=target_start)

    case = next(
        case
        for case in RaceTimeEvaluator().backtest([unknown_end, target])
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert case.status == "insufficient"
    assert case.evidence_count == 0


def test_workout_conversion_uses_utc_start_and_end() -> None:
    workouts = pd.DataFrame(
        {
            "activityType": ["Running"],
            "startDate": [pd.Timestamp("2025-01-01 12:00")],
            "startDateUtc": [pd.Timestamp("2025-01-01 11:00")],
            "endDateUtc": [pd.Timestamp("2025-01-01 12:00")],
            "distance": [10000.0],
            "duration": [3600.0],
            "averageHeartRate": [140.0],
            "maximumHeartRate": [175.0],
        }
    )

    effort = race_efforts_from_workouts(workouts)[0]

    assert effort.start == datetime(2025, 1, 1, 11)
    assert effort.end == datetime(2025, 1, 1, 12)
    assert effort.average_hr_bpm == 140
    assert effort.maximum_hr_bpm == 175


def test_environment_metadata_is_reported_but_never_used_for_correction() -> None:
    """Weather and elevation context are limitations, not automatic corrections."""
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=5000,
            duration_s=1500,
            start=evaluation_date - timedelta(days=10),
            elevation_gain_m=20,
            temperature_c=28,
            humidity_pct=80,
        ),
        _effort(
            distance_m=8000,
            duration_s=2500,
            start=evaluation_date - timedelta(days=20),
            elevation_gain_m=40,
            temperature_c=27,
            humidity_pct=75,
        ),
        _effort(
            distance_m=12000,
            duration_s=3900,
            start=evaluation_date - timedelta(days=30),
            elevation_gain_m=60,
            temperature_c=26,
            humidity_pct=70,
        ),
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 10000, evaluation_date)

    assert report.status == "sufficient"
    assert any("weather" in limitation.lower() for limitation in report.limitations)


def _calibration_efforts(evaluation_date: datetime) -> list[RaceEffort]:
    efforts = []
    for i in range(24):
        distance_m = (5 + i % 4) * 1000.0
        ascent_m = (i // 4) * 10.0
        pace_per_km = 300 + 2 * ascent_m / (distance_m / 1000)
        efforts.append(
            _effort(
                distance_m=distance_m,
                duration_s=pace_per_km * distance_m / 1000,
                elevation_gain_m=ascent_m,
                start=evaluation_date - timedelta(days=i + 1),
            )
        )
    return efforts


def test_elevation_adjustment_uses_calibrated_gain_and_preserves_original_estimates() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = _calibration_efforts(evaluation_date)
    evaluator = RaceTimeEvaluator()

    flat = evaluator.evaluate(efforts, 5000, evaluation_date)
    hilly = evaluator.evaluate(efforts, 5000, evaluation_date, expected_ascent_m=50)

    assert flat.estimates == hilly.estimates
    assert flat.elevation is not None
    assert hilly.elevation is not None
    assert flat.elevation.status == "available"
    assert hilly.elevation.coefficient_s_per_m == pytest.approx(2)
    assert hilly.elevation.adjusted_estimates["recent_pace_baseline"].predicted_seconds == (
        pytest.approx(
            flat.elevation.adjusted_estimates["recent_pace_baseline"].predicted_seconds + 100
        )
    )
    assert set(hilly.elevation.baseline_estimates) == set(hilly.elevation.adjusted_estimates)


def test_elevation_adjustment_requires_known_ascent_and_preserves_unadjusted() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(distance_m=5000, duration_s=1500, start=evaluation_date - timedelta(days=i + 1))
        for i in range(24)
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date)

    assert report.estimates
    assert report.elevation is not None
    assert report.elevation.status == "unavailable"
    assert not report.elevation.adjusted_estimates
    assert "20" in report.elevation.reason


def test_missing_ascent_does_not_change_paired_elevation_evidence() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    known = _calibration_efforts(evaluation_date)
    missing = _effort(distance_m=5000, duration_s=900, start=evaluation_date - timedelta(hours=1))
    evaluator = RaceTimeEvaluator()

    before = evaluator.evaluate(known, 5000, evaluation_date)
    after = evaluator.evaluate([*known, missing], 5000, evaluation_date)

    assert before.elevation is not None
    assert after.elevation == before.elevation
    assert after.evidence_count == before.evidence_count + 1


def test_nonfinite_effort_does_not_enter_elevation_calibration() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    known = _calibration_efforts(evaluation_date)
    invalid = _effort(
        distance_m=5000,
        duration_s=float("inf"),
        start=evaluation_date - timedelta(hours=1),
        elevation_gain_m=50,
        end=evaluation_date - timedelta(minutes=1),
    )
    evaluator = RaceTimeEvaluator()

    before = evaluator.evaluate(known, 5000, evaluation_date)
    after = evaluator.evaluate([*known, invalid], 5000, evaluation_date)

    assert after.evidence_count == before.evidence_count
    assert after.elevation == before.elevation


def test_elevation_extrapolation_is_reported() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)

    report = RaceTimeEvaluator().evaluate(
        _calibration_efforts(evaluation_date), 5000, evaluation_date, expected_ascent_m=1000
    )

    assert report.elevation is not None
    assert report.elevation.status == "available"
    assert report.elevation.extrapolated


@pytest.mark.parametrize("ascent", [-1.0, float("nan"), float("inf")])
def test_invalid_expected_ascent_is_rejected(ascent: float) -> None:
    with pytest.raises(ValueError, match="ascent"):
        RaceTimeEvaluator().evaluate([], 5000, datetime(2025, 6, 1, tzinfo=UTC), ascent)


def test_negative_fitted_elevation_effect_is_unavailable() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=effort.distance_m,
            duration_s=effort.distance_m * 0.6 - effort.duration_s,
            elevation_gain_m=effort.elevation_gain_m,
            start=effort.start,
        )
        for effort in _calibration_efforts(evaluation_date)
    ]

    report = RaceTimeEvaluator().evaluate(efforts, 5000, evaluation_date)

    assert report.elevation is not None
    assert report.elevation.status == "unavailable"
    assert "non-positive" in report.elevation.reason


def test_identical_distances_cannot_fit_linear_but_can_fit_ascent() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=2500.1,
            duration_s=800 + i * 15,
            start=evaluation_date - timedelta(days=i + 1),
            elevation_gain_m=i * 5.0,
        )
        for i in range(28)
    ]

    evaluator = RaceTimeEvaluator()
    report = evaluator.evaluate(efforts, 5000.2, evaluation_date)
    hilly = evaluator.evaluate(efforts, 5000.2, evaluation_date, expected_ascent_m=50)

    assert "linear_pace" not in report.estimates
    assert report.elevation is not None
    assert report.elevation.status == "available"
    assert report.elevation.coefficient_s_per_m == pytest.approx(3)
    assert hilly.elevation is not None
    assert hilly.elevation.adjusted_estimates["riegel"].predicted_seconds == pytest.approx(
        report.elevation.adjusted_estimates["riegel"].predicted_seconds + 150
    )


def test_missing_workout_ascent_is_not_treated_as_zero() -> None:
    start = datetime(2025, 1, 1, 11)
    route = WorkoutRoute(
        [
            RoutePoint(start, 0, 0, altitude_available=False),
            RoutePoint(start + timedelta(seconds=10), 0, 0.001, altitude_available=False),
        ]
    )
    workouts = pd.DataFrame(
        {
            "activityType": ["Running"],
            "startDate": [pd.Timestamp(start)],
            "distance": [10000.0],
            "duration": [3600.0],
            "ElevationAscended": [float("nan")],
            "route": [route],
        }
    )

    effort = race_efforts_from_workouts(workouts)[0]

    assert effort.elevation_gain_m is None


def test_backtest_elevation_uses_prior_completed_efforts_and_target_ascent() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    prior = _calibration_efforts(target_start)
    target = _effort(
        distance_m=5000,
        duration_s=1700,
        start=target_start,
        elevation_gain_m=50,
    )
    future = _effort(
        distance_m=5000,
        duration_s=500,
        start=target_start + timedelta(days=1),
        elevation_gain_m=500,
    )

    cases = RaceTimeEvaluator().backtest([*prior, target, future])
    case = next(case for case in cases if case.target_date == target_start)
    expected = RaceTimeEvaluator().evaluate(prior, 5000, target_start, expected_ascent_m=50)

    assert case.elevation == expected.elevation
    assert case.elevation is not None
    assert case.elevation.coefficient_s_per_m == pytest.approx(2)


def test_backtest_with_unknown_target_ascent_keeps_unadjusted_estimates() -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    target = _effort(distance_m=5000, duration_s=1700, start=target_start)

    cases = RaceTimeEvaluator().backtest([*_calibration_efforts(target_start), target])
    case = next(case for case in cases if case.target_date == target_start)

    assert case.estimates
    assert case.elevation is not None
    assert case.elevation.status == "unavailable"
    assert "Target ascent" in case.elevation.reason


def test_backtest_report_includes_paired_elevation_comparisons(tmp_path: Path) -> None:
    target_start = datetime(2025, 6, 1, tzinfo=UTC)
    target = _effort(distance_m=5000, duration_s=1700, start=target_start, elevation_gain_m=50)
    cases = RaceTimeEvaluator().backtest([*_calibration_efforts(target_start), target])
    output = tmp_path / "report.csv"

    evaluate_race_times.write_report(cases, output)

    report = pd.read_csv(output)
    target_rows = report[report["target_date"] == target_start.isoformat()]
    assert set(target_rows["comparison"]) == {"all_evidence", "known_ascent", "adjusted_ascent"}
    assert target_rows["target_ascent_m"].tolist() == pytest.approx([50] * len(target_rows))
    baseline = target_rows[
        (target_rows["comparison"] == "known_ascent")
        & (target_rows["method"] == "recent_pace_baseline")
    ]
    adjusted = target_rows[
        (target_rows["comparison"] == "adjusted_ascent")
        & (target_rows["method"] == "recent_pace_baseline")
    ]
    assert len(baseline) == len(adjusted) == 1


def test_prediction_cli_uses_expected_ascent_for_all_distances(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    evaluation_date = datetime(2025, 6, 1)
    zip_path = tmp_path / "export.zip"
    zip_path.touch()
    parsed = SimpleNamespace(
        workouts=pd.DataFrame({"endDateUtc": [evaluation_date]}),
        records_by_type={},
    )
    parser = MagicMock()
    parser.__enter__.return_value = parser
    parser.parse.return_value = parsed
    monkeypatch.setattr(evaluate_race_times, "ExportParser", lambda: parser)
    monkeypatch.setattr(
        evaluate_race_times,
        "race_efforts_from_workouts",
        lambda _: _calibration_efforts(evaluation_date),
    )
    monkeypatch.setattr(
        "sys.argv",
        ["evaluate_race_times", str(zip_path), "--predict", "--expected-ascent-m", "50"],
    )

    assert evaluate_race_times.main() == 0

    output = capsys.readouterr().out
    assert "50" in output
    for distance in (5000, 10000, 21097, 42195):
        assert str(distance) in output
