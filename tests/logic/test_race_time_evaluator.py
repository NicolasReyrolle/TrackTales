"""Race-time estimator evidence and backtest tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pandas as pd
import pytest

from logic.race_time_evaluator import RaceEffort, RaceTimeEvaluator, race_efforts_from_workouts
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from tests.logic.race_time_evaluator_helpers import _effort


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


def test_workout_conversion_rejects_missing_or_invalid_running_data() -> None:
    evaluation_date = datetime(2025, 1, 1)
    assert race_efforts_from_workouts(pd.DataFrame({"activityType": ["Running"]})) == []

    workouts = pd.DataFrame(
        {
            "activityType": ["Cycling", "Running", "Running"],
            "startDate": [evaluation_date, evaluation_date, "invalid date"],
            "distance": [10000.0, 0.0, 10000.0],
            "duration": [3600.0, 3600.0, 3600.0],
        }
    )

    assert race_efforts_from_workouts(workouts) == []


def test_workout_conversion_uses_route_parts_and_ignores_invalid_ascent() -> None:
    start = datetime(2025, 1, 1)
    route_part = WorkoutRoute(
        [
            RoutePoint(start + timedelta(seconds=2 * index), 0, index * 0.001, altitude=altitude)
            for index, altitude in enumerate((0, 0, 0, 20, 20, 20))
        ]
    )
    workouts = pd.DataFrame(
        {
            "activityType": ["Running"],
            "startDate": [start],
            "distance": [1000.0],
            "duration": [10.0],
            "ElevationAscended": [-1.0],
            "route_parts": [[route_part]],
            "route": [None],
        }
    )

    effort = race_efforts_from_workouts(workouts)[0]

    assert effort.gps_coverage == pytest.approx(1.0)
    assert effort.elevation_gain_m == pytest.approx(20)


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


def test_invalid_target_distance_returns_insufficient_status() -> None:
    report = RaceTimeEvaluator().evaluate([], 0, datetime(2025, 6, 1, tzinfo=UTC))

    assert report.status == "insufficient"
    assert report.evidence_count == 0
    assert not report.estimates


def test_evaluator_enforces_extrapolation_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=distance,
            duration_s=distance / 4,
            start=evaluation_date - timedelta(days=days),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]
    monkeypatch.setattr("logic.race_time_evaluator.RACE_MIN_TARGET_DISTANCE_FRACTION", 0.25)

    report = RaceTimeEvaluator().evaluate(efforts, 11000, evaluation_date)

    assert report.status == "insufficient"
    assert "extrapolation limit exceeded" in report.limitations[-1]


def test_weighted_helpers_handle_empty_values_and_invalid_quantile() -> None:
    evaluator = RaceTimeEvaluator()

    assert evaluator._weighted_median([], []) == 0
    with pytest.raises(ValueError, match="quantile"):
        evaluator._weighted_quantile([1], [1], 0)
    assert evaluator._median([1, 3]) == 2
    assert evaluator._median([1, 2, 3]) == 2


def test_single_effort_comparison_rejects_multiple_efforts() -> None:
    start = datetime(2025, 6, 1, tzinfo=UTC)
    effort = _effort(distance_m=5000, duration_s=1500, start=start)

    assert not RaceTimeEvaluator()._is_single_comparable_effort([effort, effort], 5000, 0.1)


def test_vdot_candidate_is_unavailable_for_nonpositive_effort_vdot() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    slow_efforts = [
        _effort(
            distance_m=5000,
            duration_s=1_000_000,
            start=evaluation_date - timedelta(days=days),
        )
        for days in (3, 2, 1)
    ]

    assert RaceTimeEvaluator()._vdot(slow_efforts, 5000, [1, 1, 1]) == 0
