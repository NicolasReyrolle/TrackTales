"""Tests for the performance predictions tab's presentation and input rules."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch

import pandas as pd
import pytest

from app_state import state
from logic.race_time_evaluator import ElevationEvaluation, RaceEstimate, RaceEvaluation
from logic.records_by_type import RecordsByType
from logic.workout_manager import WorkoutManager
from ui import performance_predictions_tab as predictions


def _evaluation(
    *,
    estimates: dict[str, RaceEstimate] | None = None,
    elevation: ElevationEvaluation | None = None,
    unavailable: dict[str, str] | None = None,
) -> RaceEvaluation:
    return RaceEvaluation(
        status="sufficient",
        evidence_count=3,
        estimates=estimates or {},
        limitations=(),
        elevation=elevation,
        unavailable_estimates=unavailable or {},
    )


def test_prediction_matrix_has_six_methods_and_four_targets() -> None:
    """The matrix must include every required method and target distance."""
    methods = (
        "recent_pace_baseline",
        "riegel",
        "riegel_p10",
        "vdot",
        "critical_speed",
        "segment_heart_rate",
    )
    targets = (5000, 10000, 21097, 42195)
    evaluations = {
        target: _evaluation(estimates={method: RaceEstimate(1234.0, method) for method in methods})
        for target in targets
    }

    rows = predictions._build_table_rows(evaluations, adjusted=False)

    assert len(rows) == 6
    assert set(rows[0]) == {"method", "5000", "10000", "21097", "42195"}
    assert [row["method"] for row in rows] == [
        "Recent pace baseline",
        "Riegel (median)",
        "Riegel p10",
        "VDOT-style",
        "Critical Speed",
        "Segment heart-rate-conditioned pace",
    ]
    assert all("Evidence: 3 qualifying efforts" in row["5000"] for row in rows)


def test_prediction_matrix_preserves_mixed_cell_availability() -> None:
    """An unavailable method in one cell must not suppress available estimates."""
    evaluations = {
        5000: _evaluation(
            estimates={"riegel": RaceEstimate(100.0, "riegel")},
            unavailable={"segment_heart_rate": "missing segment HR"},
        ),
        10000: _evaluation(estimates={"riegel": RaceEstimate(200.0, "riegel")}),
    }

    rows = predictions._build_table_rows(evaluations, adjusted=False)
    riegel_row = next(row for row in rows if row["method"] == "Riegel (median)")
    hr_row = next(row for row in rows if row["method"] == "Segment heart-rate-conditioned pace")

    assert "1 min 40 s" in riegel_row["5000"]
    assert "3 min 20 s" in riegel_row["10000"]
    assert "Unavailable" in hr_row["5000"]
    assert "heart-rate" in hr_row["5000"]


def test_zero_ascent_uses_unadjusted_estimate_and_positive_ascent_uses_adjusted() -> None:
    """D+ = 0 must show all-evidence results, not the adjusted zero-ascent result."""
    evaluation = _evaluation(
        estimates={"riegel": RaceEstimate(100.0, "riegel")},
        elevation=ElevationEvaluation(
            status="available",
            reason="",
            expected_ascent_m=100.0,
            evidence_count=20,
            adjusted_estimates={"riegel": RaceEstimate(200.0, "riegel", extrapolated=True)},
            extrapolated=True,
        ),
    )

    unadjusted = predictions._format_cell(evaluation, "riegel", adjusted=False)
    adjusted = predictions._format_cell(evaluation, "riegel", adjusted=True)

    assert "1 min 40 s" in unadjusted
    assert "3 min 20 s" not in unadjusted
    assert "3 min 20 s" in adjusted
    assert "Model extrapolation" in adjusted
    assert "Elevation extrapolation" in adjusted


def test_unavailable_adjustment_does_not_fall_back_to_unadjusted_estimate() -> None:
    """A positive-D+ request must not display a baseline when adjustment is unavailable."""
    evaluation = _evaluation(
        estimates={"riegel": RaceEstimate(100.0, "riegel")},
        elevation=ElevationEvaluation(
            status="unavailable",
            reason="insufficient elevation calibration",
            expected_ascent_m=150.0,
            evidence_count=3,
        ),
    )

    cell = predictions._format_cell(evaluation, "riegel", adjusted=True)

    assert "Unavailable" in cell
    assert "1 min 40 s" not in cell


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [(100, "m", 100.0), (100, "ft", 30.48)],
)
def test_expected_ascent_converts_user_unit_to_metres(
    value: int, unit: str, expected: float
) -> None:
    """D+ input must be converted to the evaluator's canonical metre unit."""
    assert predictions._convert_display_ascent_to_meters(value, unit) == pytest.approx(expected)


@pytest.mark.parametrize("value", [-1, float("nan"), float("inf"), None, "invalid", True])
def test_expected_ascent_rejects_invalid_values(value: object) -> None:
    """Negative, non-finite, and non-numeric D+ values are rejected."""
    with pytest.raises(ValueError, match="finite non-negative"):
        predictions._convert_display_ascent_to_meters(value, "m")


def test_date_cutoff_keeps_full_history_and_includes_the_end_date(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The start of the selected date range must not filter evaluator evidence."""
    workouts = pd.DataFrame(
        [
            {
                "activityType": "Running",
                "startDate": pd.Timestamp("2020-01-01"),
                "distance": 5000.0,
                "duration": 1800.0,
            },
            {
                "activityType": "Running",
                "startDate": pd.Timestamp("2025-01-03"),
                "distance": 5000.0,
                "duration": 1700.0,
            },
        ]
    )
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "workouts", WorkoutManager(workouts))
    monkeypatch.setattr(state, "records_by_type", RecordsByType(data={}))
    monkeypatch.setattr(state, "date_range_text", "2024-06-01 - 2025-01-03")
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 0.0)
    monkeypatch.setattr(state, "performance_predictions_generation", 0)

    with (
        patch(
            "ui.performance_predictions_tab.evaluate_segment_predictions", return_value={}
        ) as evaluate,
        patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh"),
    ):
        asyncio.run(predictions.calculate_performance_predictions())

    submitted_workouts = evaluate.call_args.args[0]
    analysis_date = evaluate.call_args.args[1]
    assert len(submitted_workouts) == 2
    assert analysis_date == datetime(2025, 1, 3, 23, 59, 59, 999999)


def test_invalid_ascent_input_marks_results_stale_with_feedback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid input must not retain an apparently current prediction matrix."""
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 25.0)
    monkeypatch.setattr(state, "performance_predictions_input_error", "")
    monkeypatch.setattr(state, "performance_predictions_generation", 0)
    monkeypatch.setattr(state, "performance_predictions_loading", True)
    monkeypatch.setattr(state, "performance_predictions_stale", False)

    with patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh"):
        predictions._on_ascent_change(SimpleNamespace(value=-5))

    assert state.performance_predictions_expected_ascent_m is None
    assert "finite non-negative" in state.performance_predictions_input_error
    assert state.performance_predictions_stale is True
    assert state.performance_predictions_loading is False
    assert state.performance_predictions_generation == 1


def test_stale_predictions_are_not_reloaded_automatically(monkeypatch: pytest.MonkeyPatch) -> None:
    """After a date change, selecting the nested tab must wait for Calculate."""
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "performance_predictions_loaded", True)
    monkeypatch.setattr(state, "performance_predictions_stale", True)
    monkeypatch.setattr(state, "performance_predictions_loading", False)
    monkeypatch.setattr(state, "performance_predictions_task", None)

    with patch("ui.performance_predictions_tab.asyncio.create_task") as create_task:
        predictions.schedule_performance_predictions_load()

    create_task.assert_not_called()
