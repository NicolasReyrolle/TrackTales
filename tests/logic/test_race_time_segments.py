"""GPS segment evidence and race-time reporting regressions."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from logic.race_time_evaluator import (
    BacktestCase,
    ElevationEvaluation,
    RaceEffort,
    RaceEstimate,
    RaceEvaluation,
)
from logic.race_time_segments import (
    _clip_traces,
    _critical_speed_elevation,
    _critical_speed_estimate,
    _critical_speed_parameters,
    _merge_critical_speed,
    _segment_effort,
    _SegmentEvaluator,
    _SegmentSource,
    backtest_segment_efforts,
    evaluate_segment_predictions,
)
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from tools import evaluate_race_times


def _run(
    start: datetime,
    distance: int,
    speed: float = 4,
    *,
    average_hr: float | None = None,
    maximum_hr: float | None = None,
) -> dict[str, object]:
    duration = distance / speed
    points = [
        RoutePoint(start + timedelta(seconds=i), 0, 0, speed=speed, altitude_available=False)
        for i in range(0, int(duration) + 1, 10)
    ]
    workout: dict[str, object] = {
        "activityType": "Running",
        "startDate": start,
        "endDate": start + timedelta(seconds=duration),
        "distance": float(distance),
        "duration": duration,
        "route": WorkoutRoute(points),
    }
    if average_hr is not None:
        workout["averageHeartRate"] = average_hr
    if maximum_hr is not None:
        workout["maximumHeartRate"] = maximum_hr
    return workout


def test_segment_backtest_uses_half_actual_distance_and_completed_prior_workouts(
    tmp_path: Path,
) -> None:
    target_start = datetime(2025, 6, 1)
    workouts = pd.DataFrame(
        [
            *[_run(target_start - timedelta(days=i), 4000) for i in (3, 2, 1)],
            _run(target_start - timedelta(minutes=5), 4000, 8),
            _run(target_start, 6000),
            _run(target_start + timedelta(days=1), 4000, 8),
        ]
    )

    cases = backtest_segment_efforts(workouts)
    target = next(
        case
        for case in cases
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert target.status == "sufficient"
    assert target.evidence_count == 3
    assert target.estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(1500)
    assert target.estimates["riegel_p10"].predicted_seconds == pytest.approx(750 * 2**1.06)
    output = tmp_path / "report.csv"
    evaluate_race_times.write_report([], output, [target])
    rows = pd.read_csv(output)
    fast = rows[(rows["comparison"] == "all_evidence") & (rows["method"] == "riegel_p10")]
    assert len(fast) == 1
    assert fast.iloc[0]["predicted_seconds"] == pytest.approx(750 * 2**1.06)


def test_segment_backtest_retains_existing_speed_present_gap_behavior() -> None:
    target_start = datetime(2025, 6, 1)
    runs = [_run(target_start - timedelta(days=i), 4000) for i in (3, 2, 1)]
    for run in runs:
        route = run["route"]
        assert isinstance(route, WorkoutRoute)
        run["route"] = WorkoutRoute([route.points[0], route.points[-1]])
    workouts = pd.DataFrame([*runs, _run(target_start, 6000)])

    cases = backtest_segment_efforts(workouts)
    target = next(
        case
        for case in cases
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert target.status == "sufficient"
    assert target.evidence_count == 3


def test_segment_backtest_rejects_route_points_after_parent_workout() -> None:
    target_start = datetime(2025, 6, 1)
    runs = [_run(target_start - timedelta(days=i), 4000) for i in (3, 2, 1)]
    invalid_route = _run(target_start + timedelta(days=1), 4000)["route"]
    runs[0]["route"] = invalid_route

    cases = backtest_segment_efforts(pd.DataFrame([*runs, _run(target_start, 6000)]))
    target = next(
        case
        for case in cases
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert target.status == "insufficient"
    assert target.evidence_count == 2


def test_segment_backtest_clips_out_of_bounds_points_but_keeps_valid_trace() -> None:
    target_start = datetime(2025, 6, 1)
    runs = [_run(target_start - timedelta(days=i), 4000) for i in (3, 2, 1)]
    route = runs[0]["route"]
    assert isinstance(route, WorkoutRoute)
    start, end = route.points[0], route.points[-1]
    runs[0]["route"] = WorkoutRoute(
        [
            RoutePoint(start.time - timedelta(seconds=10), 0, 0, speed=4),
            *route.points,
            RoutePoint(end.time + timedelta(seconds=10), 0, 0, speed=4),
        ]
    )

    cases = backtest_segment_efforts(pd.DataFrame([*runs, _run(target_start, 6000)]))
    target = next(
        case
        for case in cases
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert target.status == "sufficient"
    assert target.evidence_count == 3
    assert target.estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(1500)


def test_segment_predictions_use_half_target_and_only_completed_workouts() -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame(
        [
            *[_run(cutoff - timedelta(days=i), 4000) for i in (3, 2, 1)],
            _run(cutoff - timedelta(minutes=5), 4000, 8),
        ]
    )

    predictions = evaluate_segment_predictions(
        workouts, cutoff.replace(tzinfo=UTC), expected_ascent_m=50
    )

    assert predictions[5000].evidence_count == 3
    assert predictions[5000].estimates["recent_pace_baseline"].predicted_seconds == pytest.approx(
        1260
    )
    assert predictions[10000].status == "insufficient"


def test_segment_predictions_include_fast_riegel_and_preserve_median() -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame(
        [
            _run(cutoff - timedelta(days=3), 4000, 2.5),
            _run(cutoff - timedelta(days=2), 4000, 4),
            _run(cutoff - timedelta(days=1), 4000, 5),
        ]
    )

    result = evaluate_segment_predictions(workouts, cutoff, 0)[5000]

    assert result.estimates["riegel_p10"].predicted_seconds == pytest.approx(500 * 2**1.06)
    assert result.estimates["riegel"].predicted_seconds == pytest.approx(630 * 2**1.06)


def test_segment_heart_rate_candidate_uses_samples_and_target_race_band() -> None:
    cutoff = datetime(2025, 6, 1)
    runs = [
        _run(
            cutoff - timedelta(days=days),
            4000,
            speed,
            maximum_hr=180,
        )
        for days, speed in ((3, 2.5), (2, 3.0), (1, 3.5))
    ]
    samples: list[dict[str, object]] = []
    for run, heart_rate in zip(runs, (120.0, 140.0, 160.0), strict=True):
        route = run["route"]
        assert isinstance(route, WorkoutRoute)
        samples.extend({"startDate": point.time, "value": heart_rate} for point in route.points)

    estimate = evaluate_segment_predictions(
        pd.DataFrame(runs),
        cutoff,
        expected_ascent_m=0,
        heart_rate_samples=pd.DataFrame(samples),
    )[5000].estimates["segment_heart_rate"]

    expected_target_hr = 180 * 0.975
    expected_speed = -0.5 + 0.025 * expected_target_hr
    assert estimate.predicted_seconds == pytest.approx(5000 / expected_speed, abs=15)
    assert estimate.extrapolated


def test_segment_heart_rate_is_unavailable_without_segment_samples() -> None:
    cutoff = datetime(2025, 6, 1)
    runs = [
        _run(
            cutoff - timedelta(days=days),
            4000,
            average_hr=120 + 10 * days,
            maximum_hr=180,
        )
        for days in (3, 2, 1)
    ]

    result = evaluate_segment_predictions(pd.DataFrame(runs), cutoff, expected_ascent_m=0)[5000]

    assert "segment_heart_rate" not in result.estimates
    assert "segment_heart_rate" in result.unavailable_estimates
    assert "valid average heart rate" in result.unavailable_estimates["segment_heart_rate"]


def test_critical_speed_fits_multiple_segment_distances() -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame([_run(cutoff - timedelta(days=i), 6000, 4) for i in (3, 2, 1)])

    results = evaluate_segment_predictions(workouts, cutoff, 0)

    assert results[5000].estimates["critical_speed"].predicted_seconds == pytest.approx(1250, abs=1)
    assert results[10000].estimates["critical_speed"].extrapolated
    assert "critical_speed" not in results[21097].estimates


def test_critical_speed_rejects_missing_distances_and_excessive_extrapolation() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance_m=distance,
            duration_s=(distance - 500) / 4,
            start=cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]

    estimate, reason = _critical_speed_estimate(
        [RaceEffort(5000, 1000, effort.start, end=effort.end) for effort in efforts], 5000, cutoff
    )
    distant_estimate, distant_reason = _critical_speed_estimate(efforts, 11000, cutoff)

    assert estimate is None
    assert reason is not None
    assert "3 distinct segment distances" in reason
    assert distant_estimate is None
    assert distant_reason is not None
    assert "half the target distance" in distant_reason


def test_critical_speed_enforces_extrapolation_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            (distance - 500) / 4,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]
    monkeypatch.setattr("logic.race_time_segments.RACE_MIN_TARGET_DISTANCE_FRACTION", 0.25)

    estimate, reason = _critical_speed_estimate(efforts, 11000, cutoff)

    assert estimate is None
    assert reason == "Critical Speed extrapolation limit exceeded."


def test_critical_speed_rejects_nonvarying_segment_durations() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            600,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]

    critical_speed, d_prime, reason = _critical_speed_parameters(efforts, cutoff)

    assert critical_speed is None
    assert d_prime is None
    assert reason == "Critical Speed segment durations do not vary enough to fit."


def test_critical_speed_rejects_target_at_or_below_d_prime() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            (distance - 6000) / 4,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 10000), (2, 12000), (1, 14000))
    ]

    estimate, reason = _critical_speed_estimate(efforts, 5000, cutoff)

    assert estimate is None
    assert reason == "Critical Speed D-prime is not below the target distance."


def test_critical_speed_rejects_invalid_fitted_parameters() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            distance + 6000,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]

    estimate, reason = _critical_speed_estimate(efforts, 5000, cutoff)

    assert estimate is None
    assert reason == "Critical Speed fit produced invalid CS or D-prime values."


def test_critical_speed_rejects_recency_weights_that_underflow() -> None:
    evaluation_date = datetime(9999, 1, 1)
    efforts = [
        RaceEffort(distance, 1000, datetime(1, 1, days), end=datetime(1, 1, days + 1))
        for days, distance in ((1, 1000), (2, 3000), (3, 5000))
    ]

    critical_speed, d_prime, reason = _critical_speed_parameters(efforts, evaluation_date)

    assert critical_speed is None
    assert d_prime is None
    assert reason == "Critical Speed fit has no positive finite recency weight."


def test_critical_speed_elevation_uses_paired_known_ascent_segments() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = []
    for days in (3, 2, 1):
        start = cutoff - timedelta(days=days)
        ascent = float(days * 5)
        for distance in (1000, 3000, 5000):
            efforts.append(
                RaceEffort(
                    distance,
                    (distance - 500) / 4 + 2 * ascent,
                    start,
                    end=start + timedelta(hours=1),
                    elevation_gain_m=ascent,
                )
            )
    elevation = ElevationEvaluation("available", "", 100, len(efforts), 2)

    result = _critical_speed_elevation(efforts, 5000, cutoff, elevation)

    assert "critical_speed" in result.baseline_estimates
    assert result.adjusted_estimates["critical_speed"].predicted_seconds == pytest.approx(1325)
    assert not elevation.adjusted_estimates


def test_critical_speed_elevation_preserves_unavailable_or_inapplicable_evaluation() -> None:
    cutoff = datetime(2025, 6, 1)
    unavailable = ElevationEvaluation("unavailable", "insufficient calibration", 100, 0)
    missing_coefficient = ElevationEvaluation("available", "", 100, 0)
    insufficient_efforts = [
        RaceEffort(1000, 100, cutoff - timedelta(days=days), elevation_gain_m=10) for days in (2, 1)
    ]

    assert _critical_speed_elevation([], 5000, cutoff, unavailable) is unavailable
    assert _critical_speed_elevation([], 5000, cutoff, missing_coefficient) is missing_coefficient
    assert _critical_speed_elevation(
        insufficient_efforts,
        5000,
        cutoff,
        ElevationEvaluation("available", "", 100, 2, 2),
    ) == ElevationEvaluation("available", "", 100, 2, 2)


def test_critical_speed_elevation_skips_missing_ascent_and_nonpositive_flat_efforts() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            (distance - 500) / 4 + 0.1 * ascent,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
            elevation_gain_m=ascent,
        )
        for days, distance, ascent in (
            (3, 1000, 50),
            (3, 3000, 50),
            (3, 5000, 50),
            (2, 1000, 100),
            (2, 3000, 100),
            (2, 5000, 100),
            (1, 1000, 150),
            (1, 3000, 150),
            (1, 5000, 150),
        )
    ]
    elevation = ElevationEvaluation("available", "", 100, len(efforts), 100)

    assert _critical_speed_elevation(efforts, 5000, cutoff, elevation) is elevation
    no_ascent_target = ElevationEvaluation("available", "", None, len(efforts), 2)
    assert _critical_speed_elevation(efforts, 5000, cutoff, no_ascent_target) is no_ascent_target


def test_critical_speed_elevation_preserves_result_when_adjusted_fit_fails() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = []
    for days in (3, 2, 1):
        start = cutoff - timedelta(days=days)
        for distance, ascent in ((1000, 12.5), (3000, 262.5), (5000, 512.5)):
            efforts.append(
                RaceEffort(
                    distance,
                    100 + 2 * ascent,
                    start,
                    end=start + timedelta(hours=1),
                    elevation_gain_m=ascent,
                )
            )
    elevation = ElevationEvaluation("available", "", 100, len(efforts), 2)

    assert _critical_speed_elevation(efforts, 5000, cutoff, elevation) is elevation


def test_segment_effort_rejects_missing_window_and_nonpositive_duration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = datetime(2025, 6, 1)
    trace = WorkoutRoute(
        [
            RoutePoint(start, 0, 0),
            RoutePoint(start + timedelta(seconds=10), 0, 0.001),
        ]
    )
    source = _SegmentSource(
        RaceEffort(1000, 10, start, end=start + timedelta(seconds=10)),
        [trace],
        1,
    )
    find_window = "logic.race_time_segments.find_fastest_segment_indices"
    monkeypatch.setattr(find_window, lambda *_: None)
    assert _segment_effort(source, 500) is None
    monkeypatch.setattr(find_window, lambda *_: (trace, 0, 0))
    assert _segment_effort(source, 500) is None


def test_clip_traces_returns_empty_without_completed_workout_end() -> None:
    start = datetime(2025, 6, 1)
    trace = WorkoutRoute(
        [RoutePoint(start, 0, 0), RoutePoint(start + timedelta(seconds=10), 0, 0.001)]
    )

    assert _clip_traces([trace], RaceEffort(1000, 10, start)) == []


def test_critical_speed_can_supply_estimate_when_half_distance_segments_are_insufficient() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(
            distance,
            (distance - 500) / 4,
            cutoff - timedelta(days=days),
            end=cutoff - timedelta(days=days) + timedelta(hours=1),
        )
        for days, distance in ((3, 1000), (2, 3000), (1, 5000))
    ]
    result = RaceEvaluation("insufficient", 0, {}, ("no qualifying efforts",))

    merged = _merge_critical_speed(result, efforts, 5000, cutoff)

    assert merged.status == "sufficient"
    assert merged.evidence_count == 3
    assert merged.estimates["critical_speed"].predicted_seconds == pytest.approx(1125)
    assert not merged.limitations


def test_segment_predictions_without_workout_columns_are_insufficient() -> None:
    results = evaluate_segment_predictions(pd.DataFrame(), datetime(2025, 6, 1), 0)

    assert results
    assert all(result.status == "insufficient" for result in results.values())
    assert all(result.evidence_count == 0 for result in results.values())


def test_segment_predictions_reject_insufficient_route_coverage() -> None:
    cutoff = datetime(2025, 6, 1)
    run = _run(cutoff - timedelta(days=1), 4000)
    run["route"] = WorkoutRoute(
        [
            RoutePoint(cutoff - timedelta(days=1), 0, 0),
            RoutePoint(cutoff - timedelta(days=1) + timedelta(seconds=10), 0, 0),
        ]
    )

    results = evaluate_segment_predictions(pd.DataFrame([run]), cutoff, 0)

    assert all(result.evidence_count == 0 for result in results.values())


def test_segment_predictions_reject_workouts_ending_before_they_start() -> None:
    cutoff = datetime(2025, 6, 1)
    run = _run(cutoff - timedelta(days=1), 4000)
    run["endDate"] = cutoff - timedelta(days=1, seconds=1)

    results = evaluate_segment_predictions(pd.DataFrame([run]), cutoff, 0)

    assert all(result.evidence_count == 0 for result in results.values())


def test_critical_speed_backtest_excludes_target_workout_segments() -> None:
    target_start = datetime(2025, 6, 1)
    prior = [_run(target_start - timedelta(days=i), 6000, 4) for i in (3, 2, 1)]
    target = _run(target_start, 5000, 10)

    case = next(
        case
        for case in backtest_segment_efforts(pd.DataFrame([*prior, target]))
        if case.target_date == target_start and case.target_distance_m == 5000
    )

    assert case.estimates["critical_speed"].predicted_seconds == pytest.approx(1250, abs=1)


def test_critical_speed_requires_three_distinct_prior_workouts() -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame([_run(cutoff - timedelta(days=i), 6000, 4) for i in (2, 1)])

    result = evaluate_segment_predictions(workouts, cutoff, 0)[5000]

    assert "critical_speed" not in result.estimates
    assert "3 distinct completed workouts" in result.unavailable_estimates["critical_speed"]


def test_critical_speed_long_segment_supports_marathon_within_two_times_cap() -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame([_run(cutoff - timedelta(days=i), 22000, 4) for i in (3, 2, 1)])

    estimate = evaluate_segment_predictions(workouts, cutoff, 0)[42195].estimates["critical_speed"]

    assert estimate.predicted_seconds > 0
    assert estimate.extrapolated


def test_csv_reports_extrapolated_and_unavailable_candidates(tmp_path: Path) -> None:
    target_date = datetime(2025, 1, 1)
    case = BacktestCase(
        target_distance_m=5000,
        target_date=target_date,
        actual_seconds=1500,
        status="sufficient",
        evidence_count=3,
        estimates={"critical_speed": RaceEstimate(1400, "critical_speed", True)},
        actual_distance_m=5000,
        unavailable_estimates={"heart_rate": "No observed maximum."},
    )
    output = tmp_path / "report.csv"

    evaluate_race_times.write_report([case], output)

    rows = pd.read_csv(output)
    critical_speed = rows[rows["method"] == "critical_speed"].iloc[0]
    heart_rate = rows[rows["method"] == "heart_rate"].iloc[0]
    assert critical_speed["model_extrapolated"]
    assert heart_rate["status"] == "unavailable"
    assert heart_rate["reason"] == "No observed maximum."


def test_fast_riegel_uses_recency_weights_instead_of_the_fastest_effort() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = [
        RaceEffort(2500, 500, cutoff - timedelta(days=3650)),
        RaceEffort(2500, 800, cutoff - timedelta(days=1)),
        RaceEffort(2500, 1000, cutoff - timedelta(days=2)),
    ]

    result = _SegmentEvaluator().evaluate(efforts, 5000, cutoff)

    assert result.estimates["riegel_p10"].predicted_seconds == pytest.approx(800 * 2**1.06)


def test_fast_riegel_rejects_zero_total_weight() -> None:
    with pytest.raises(ValueError, match="positive finite total weight"):
        _SegmentEvaluator._weighted_quantile([1000], [0], 0.1)


def test_fast_riegel_has_paired_elevation_estimates() -> None:
    cutoff = datetime(2025, 6, 1)
    efforts = []
    for i in range(24):
        start = cutoff - timedelta(days=i + 1)
        ascent = float(i * 5)
        average_hr = float(140 + 4 * (i % 6))
        duration = 800 + ascent * 0.1 - (average_hr - 150) * 2
        efforts.append(
            RaceEffort(
                2500,
                duration,
                start,
                elevation_gain_m=ascent,
                end=start + timedelta(hours=1),
                average_hr_bpm=average_hr,
                maximum_hr_bpm=190,
            )
        )

    evaluator = _SegmentEvaluator()
    flat = evaluator.evaluate(efforts, 5000, cutoff, expected_ascent_m=0)
    hilly = evaluator.evaluate(efforts, 5000, cutoff, expected_ascent_m=30)

    assert flat.elevation is not None
    assert hilly.elevation is not None
    assert flat.elevation.status == hilly.elevation.status == "available"
    assert hilly.elevation.coefficient_s_per_m is not None
    assert "riegel_p10" in hilly.elevation.baseline_estimates
    assert "segment_heart_rate" in hilly.elevation.baseline_estimates
    assert "segment_heart_rate" in hilly.elevation.adjusted_estimates
    assert hilly.elevation.adjusted_estimates["riegel_p10"].predicted_seconds == pytest.approx(
        flat.elevation.adjusted_estimates["riegel_p10"].predicted_seconds
        + hilly.elevation.coefficient_s_per_m * 30
    )


def test_prediction_output_includes_selected_segment_candidate(
    capsys: pytest.CaptureFixture[str],
) -> None:
    cutoff = datetime(2025, 6, 1)
    workouts = pd.DataFrame([_run(cutoff - timedelta(days=i), 4000) for i in (3, 2, 1)])
    workouts["endDateUtc"] = pd.to_datetime(workouts["endDate"], utc=True)
    efforts = evaluate_race_times.race_efforts_from_workouts(workouts)

    assert evaluate_race_times.print_predictions(workouts, efforts, 50) == 0

    output = capsys.readouterr().out
    assert (
        "Experimental GPS-segment candidates include Riegel p10, Critical Speed and HR pace."
        in output
    )
    assert "5000 m segments: sufficient" in output
    assert "all_evidence riegel:" in output
    assert "all_evidence riegel_p10 (extrapolated):" in output
    assert "segment_heart_rate unavailable:" in output
    assert "elevation unavailable:" in output


def test_backtest_summary_reports_zero_cases_insufficiency_and_method_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    estimates = {
        "recent_pace_baseline": RaceEstimate(110, "recent_pace_baseline"),
        "riegel": RaceEstimate(120, "riegel"),
    }
    cases = [
        BacktestCase(5000, datetime(2025, 1, 1), 100, "sufficient", 3, estimates, 5000),
        BacktestCase(5000, datetime(2025, 1, 2), 100, "insufficient", 0, {}, 5000),
    ]

    evaluate_race_times.print_backtest_summary(cases, "workouts")

    output = capsys.readouterr().out
    assert "5000 m: 2 targets, 1 sufficient, 1 insufficient, coverage 50.0%" in output
    assert "recent_pace_baseline: n=1, MAPE=10.00%" in output
    assert "riegel: n=1, MAPE=20.00%" in output
    assert "42195 m: 0 targets" in output


def test_csv_labels_both_evidence_sources(tmp_path: Path) -> None:
    case = BacktestCase(5000, datetime(2025, 1, 1), 100, "insufficient", 0, {}, 5000)
    output = tmp_path / "report.csv"

    evaluate_race_times.write_report([case], output, [case])

    assert pd.read_csv(output)["evidence_source"].tolist() == ["workouts", "segments"]


def test_backtest_cli_does_not_create_csv_without_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zip_path = tmp_path / "export.zip"
    zip_path.touch()
    parsed = SimpleNamespace(workouts=pd.DataFrame(), records_by_type={})
    parser = MagicMock()
    parser.__enter__.return_value = parser
    parser.parse.return_value = parsed
    monkeypatch.setattr(evaluate_race_times, "ExportParser", lambda: parser)
    monkeypatch.setattr(evaluate_race_times, "race_efforts_from_workouts", lambda _: [])
    monkeypatch.setattr(evaluate_race_times, "backtest_segment_efforts", lambda *_, **__: [])
    write_report = MagicMock()
    monkeypatch.setattr(evaluate_race_times, "write_report", write_report)
    monkeypatch.setattr("sys.argv", ["evaluate_race_times", str(zip_path)])

    assert evaluate_race_times.main() == 0
    write_report.assert_not_called()
