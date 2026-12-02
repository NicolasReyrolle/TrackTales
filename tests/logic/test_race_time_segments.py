"""GPS segment evidence and race-time reporting regressions."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from logic.race_time_evaluator import BacktestCase, RaceEffort, RaceEstimate
from logic.race_time_segments import (
    _SegmentEvaluator,
    backtest_segment_efforts,
    evaluate_segment_predictions,
)
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from tools import evaluate_race_times


def _run(start: datetime, distance: int, speed: float = 4) -> dict[str, object]:
    duration = distance / speed
    points = [
        RoutePoint(start + timedelta(seconds=i), 0, 0, speed=speed, altitude_available=False)
        for i in range(0, int(duration) + 1, 10)
    ]
    return {
        "activityType": "Running",
        "startDate": start,
        "endDate": start + timedelta(seconds=duration),
        "distance": float(distance),
        "duration": duration,
        "route": WorkoutRoute(points),
    }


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
        duration = 800 + ascent * 2
        efforts.append(
            RaceEffort(
                2500, duration, start, elevation_gain_m=ascent, end=start + timedelta(hours=1)
            )
        )

    evaluator = _SegmentEvaluator()
    flat = evaluator.evaluate(efforts, 5000, cutoff, expected_ascent_m=0)
    hilly = evaluator.evaluate(efforts, 5000, cutoff, expected_ascent_m=30)

    assert flat.elevation is not None
    assert hilly.elevation is not None
    assert flat.elevation.status == hilly.elevation.status == "available"
    assert "riegel_p10" in hilly.elevation.baseline_estimates
    assert hilly.elevation.adjusted_estimates["riegel_p10"].predicted_seconds == pytest.approx(
        flat.elevation.adjusted_estimates["riegel_p10"].predicted_seconds + 60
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
    assert "Provisional candidate: segment Riegel p10" in output
    assert "5000 m segments: sufficient" in output
    assert "all_evidence riegel:" in output
    assert "all_evidence riegel_p10:" in output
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
    parsed = SimpleNamespace(workouts=pd.DataFrame())
    parser = MagicMock()
    parser.__enter__.return_value = parser
    parser.parse.return_value = parsed
    monkeypatch.setattr(evaluate_race_times, "ExportParser", lambda: parser)
    monkeypatch.setattr(evaluate_race_times, "race_efforts_from_workouts", lambda _: [])
    monkeypatch.setattr(evaluate_race_times, "backtest_segment_efforts", lambda *_: [])
    write_report = MagicMock()
    monkeypatch.setattr(evaluate_race_times, "write_report", write_report)
    monkeypatch.setattr("sys.argv", ["evaluate_race_times", str(zip_path)])

    assert evaluate_race_times.main() == 0
    write_report.assert_not_called()
