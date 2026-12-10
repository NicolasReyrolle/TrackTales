"""Race-time elevation calibration tests."""

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pandas as pd
import pytest

from logic.race_time_evaluator import RaceTimeEvaluator, race_efforts_from_workouts
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from tests.logic.race_time_evaluator_helpers import _calibration_efforts, _effort
from tools import evaluate_race_times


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


def test_elevation_fit_reports_constant_ascent_per_distance() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = [
        _effort(
            distance_m=distance,
            duration_s=distance / 4 + 100,
            start=evaluation_date - timedelta(days=days),
            elevation_gain_m=distance / 1000 * 20,
        )
        for days, distance in ((3, 5000), (2, 6000), (1, 7000))
    ]

    coefficient, reason = RaceTimeEvaluator()._fit_elevation_coefficient(efforts, evaluation_date)

    assert coefficient is None
    assert "variation in both distance and ascent" in reason


def test_elevation_fit_rejects_distance_and_ascent_collinearity() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    efforts = []
    for days, distance in ((4, 5000), (3, 6000), (2, 7000), (1, 8000)):
        distance_km = distance / 1000
        gradient = 20 + 10 * distance_km
        efforts.append(
            _effort(
                distance_m=distance,
                duration_s=distance / 4 + gradient * distance_km,
                start=evaluation_date - timedelta(days=days),
                elevation_gain_m=gradient * distance_km,
            )
        )

    coefficient, reason = RaceTimeEvaluator()._fit_elevation_coefficient(efforts, evaluation_date)

    assert coefficient is None
    assert "vary independently enough" in reason


def test_elevation_adjustment_reports_when_no_candidate_estimates_fit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    evaluator = RaceTimeEvaluator()
    monkeypatch.setattr(evaluator, "_candidate_estimates", lambda *args, **kwargs: {})

    elevation = evaluator._build_elevation_evaluation(
        _calibration_efforts(evaluation_date),
        5000,
        evaluation_date,
        50,
        2,
        None,
    )

    assert elevation.status == "unavailable"
    assert elevation.reason == "No comparable candidate estimates."


def test_elevation_adjustment_rejects_insufficient_known_ascent_distance() -> None:
    evaluation_date = datetime(2025, 6, 1, tzinfo=UTC)
    short_known = [
        _effort(
            distance_m=1000,
            duration_s=300,
            start=evaluation_date - timedelta(days=days),
            elevation_gain_m=float(days * 5),
        )
        for days in range(1, 25)
    ]
    longer_unadjusted = [
        _effort(
            distance_m=distance,
            duration_s=distance / 4,
            start=evaluation_date - timedelta(days=days),
        )
        for days, distance in ((3, 6000), (2, 8000), (1, 12000))
    ]

    report = RaceTimeEvaluator().evaluate(
        [*short_known, *longer_unadjusted], 10000, evaluation_date
    )

    assert report.elevation is not None
    assert report.elevation.status == "unavailable"
    assert report.elevation.reason == "insufficient distance evidence"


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
