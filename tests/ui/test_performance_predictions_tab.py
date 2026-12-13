"""Tests for the performance predictions tab's presentation and input rules."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from app_state import state
from i18n.core import _load_po_translation
from logic.race_time_evaluator import ElevationEvaluation, RaceEstimate, RaceEvaluation
from logic.records_by_type import RecordsByType
from logic.workout_manager import WorkoutManager
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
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
    assert set(rows[0]) == {
        "method",
        "method_tooltip",
        "5000",
        "10000",
        "21097",
        "42195",
        "5000_tooltip",
        "10000_tooltip",
        "21097_tooltip",
        "42195_tooltip",
    }
    assert [row["method"] for row in rows] == [
        "Recent pace baseline",
        "Riegel (median)",
        "Riegel p10",
        "VDOT-style",
        "Critical Speed",
        "Segment heart-rate-conditioned pace",
    ]
    assert [row["method_tooltip"] for row in rows] == [
        "Scales the weighted-median recent segment pace to the target distance.",
        "Applies the Riegel formula to each segment, then takes the weighted median.",
        "Uses the recency-weighted 10th percentile of Riegel projections.",
        "Predicts race time from the weighted-median VDOT estimate.",
        "Fits critical speed and D-prime from segments at varied distances.",
        "Uses heart rates measured on GPS segments to estimate pace at target effort.",
    ]
    assert all(row["5000"] == "20 min 34 s" for row in rows)
    assert all("Evidence: 3 qualifying efforts" in row["5000_tooltip"] for row in rows)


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

    assert riegel_row["5000"] == "1 min 40 s"
    assert riegel_row["10000"] == "3 min 20 s"
    assert hr_row["5000"] == "-"
    assert "heart-rate" in hr_row["5000_tooltip"]
    assert hr_row["21097"] == "-"
    assert "No evaluation is available" in hr_row["21097_tooltip"]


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

    assert unadjusted[0] == "1 min 40 s"
    assert adjusted[0] == "3 min 20 s"
    assert "Model extrapolation" in adjusted[1]
    assert "Elevation extrapolation" in adjusted[1]
    assert "extrapolation" not in unadjusted[1].lower()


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

    assert cell[0] == "-"
    assert "Unavailable" in cell[1]
    assert "1 min 40 s" not in cell[0]


@pytest.mark.parametrize(
    ("reason", "explanation"),
    [
        (
            "At least 20 completed workouts with known ascent are required.",
            "The experimental D+ model lacks sufficient valid ascent calibration evidence.",
        ),
        (
            "insufficient distance evidence",
            "The D+ adjustment is outside the range supported by the evidence.",
        ),
        (
            "Distance and ascent do not vary independently enough for calibration.",
            "Elevation calibration requires more variation in ascent relative to distance.",
        ),
        (
            "The fitted elevation effect is non-positive or invalid.",
            "The D+ calibration produced an invalid result.",
        ),
        (
            "No comparable candidate estimates.",
            "No adjusted estimate is available for this method and distance.",
        ),
        ("unexpected calibration failure", "The experimental D+ calibration is unavailable."),
    ],
)
def test_method_tooltips_explain_unavailable_elevation_calibration(
    reason: str, explanation: str
) -> None:
    methods = ("critical_speed", "segment_heart_rate")
    evaluation = _evaluation(
        estimates={method: RaceEstimate(100.0, method) for method in methods},
        elevation=ElevationEvaluation(
            status="unavailable",
            reason=reason,
            expected_ascent_m=150.0,
            evidence_count=3,
        ),
    )

    rows = predictions._build_table_rows({5000: evaluation}, adjusted=True)

    for row in (rows[4], rows[5]):
        assert row["5000"] == "-"
        assert row["5000_tooltip"] == f"Unavailable: {explanation}"


@pytest.mark.parametrize("method", ["critical_speed", "segment_heart_rate"])
def test_missing_adjusted_method_estimate_does_not_claim_missing_unadjusted_evidence(
    method: str,
) -> None:
    evaluation = _evaluation(
        estimates={method: RaceEstimate(100.0, method)},
        elevation=ElevationEvaluation(
            status="available",
            reason="",
            expected_ascent_m=150.0,
            evidence_count=20,
        ),
    )

    cell = predictions._format_cell(evaluation, method, adjusted=True)

    assert cell == (
        "-",
        "Unavailable: No adjusted estimate is available for this method and distance.",
    )


@pytest.mark.parametrize(
    ("method", "expected"),
    [
        ("critical_speed", "Requires enough distinct GPS-segment distances"),
        ("segment_heart_rate", "Requires valid heart-rate observations"),
    ],
)
def test_unadjusted_method_failures_keep_method_specific_explanations(
    method: str, expected: str
) -> None:
    evaluation = _evaluation(unavailable={method: "insufficient method evidence"})

    assert expected in predictions._format_cell(evaluation, method, adjusted=False)[1]


@pytest.mark.parametrize("method", ["critical_speed", "segment_heart_rate"])
def test_adjusted_insufficient_evidence_is_not_misattributed_to_method(method: str) -> None:
    evaluation = RaceEvaluation(
        status="insufficient",
        evidence_count=0,
        estimates={},
        limitations=("insufficient distance evidence",),
    )

    assert predictions._format_cell(evaluation, method, adjusted=True) == (
        "-",
        "Unavailable: Insufficient qualifying GPS-segment evidence for this distance.",
    )


@pytest.mark.parametrize("adjusted", [False, True])
def test_extrapolation_failure_explains_distance_limit(adjusted: bool) -> None:
    evaluation = RaceEvaluation(
        status="insufficient",
        evidence_count=1,
        estimates={},
        limitations=("extrapolation limit exceeded",),
    )

    value, tooltip = predictions._format_cell(evaluation, "riegel", adjusted=adjusted)

    assert value == "-"
    assert "distance evidence exceeds" in tooltip


def test_unavailable_adjusted_estimate_keeps_elevation_extrapolation_warning() -> None:
    evaluation = _evaluation(
        estimates={"riegel": RaceEstimate(100.0, "riegel")},
        elevation=ElevationEvaluation(
            status="available",
            reason="",
            expected_ascent_m=150.0,
            evidence_count=20,
            extrapolated=True,
        ),
    )

    value, tooltip = predictions._format_cell(evaluation, "riegel", adjusted=True)

    assert value == "-"
    assert "No adjusted estimate" in tooltip
    assert "Elevation extrapolation" in tooltip


def test_prediction_results_attach_tooltips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Each distance renders a tooltip."""
    monkeypatch.setattr(state, "performance_predictions", {5000: _evaluation()})
    monkeypatch.setattr(state, "performance_predictions_applied_ascent_m", 0.0)
    with (
        patch("ui.performance_predictions_tab.ui.table") as table,
        patch("ui.performance_predictions_tab.ui.label"),
        patch("ui.performance_predictions_tab.ui.badge") as badge,
        patch("ui.performance_predictions_tab.ui.row"),
    ):
        predictions._render_prediction_results()

    badge.assert_not_called()
    columns = table.call_args.kwargs["columns"]
    assert columns[0]["align"] == "left"
    assert all(column["align"] == "center" for column in columns[1:])
    slots = table.return_value.add_slot.call_args_list
    assert {call.args[0] for call in slots} == {
        "body-cell-method",
        "body-cell-5000",
        "body-cell-10000",
        "body-cell-21097",
        "body-cell-42195",
    }
    assert all("<q-tooltip>" in call.args[1] and "_tooltip" in call.args[1] for call in slots)
    method_slot = next(call.args[1] for call in slots if call.args[0] == "body-cell-method")
    assert "q-icon" in method_slot
    assert "method_tooltip" in method_slot


def test_prediction_results_display_saved_utc_dates_and_cutoff_explanation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "performance_predictions", {5000: _evaluation()})
    monkeypatch.setattr(state, "performance_predictions_applied_ascent_m", 0.0)
    monkeypatch.setattr(state, "performance_predictions_analysis_date", datetime(2025, 1, 4, 4, 59))
    monkeypatch.setattr(state, "performance_predictions_latest_effort", datetime(2024, 12, 24, 21))
    monkeypatch.setattr(state, "date_range_text", "2026-01-01 - 2026-12-31")
    with patch("ui.performance_predictions_tab.ui") as ui:
        predictions._render_prediction_results()
        predictions._render_methodology()

    labels = [call.args[0] for call in ui.label.call_args_list]
    assert "Analysis cutoff: 1/4/25" in labels
    assert "Latest relevant effort: 12/24/24" in labels
    markdown = ui.markdown.call_args.args[0]
    assert "The selected range's end sets the cutoff in export-local dates;" in markdown
    assert "The start of the selected date range does not discard older evidence." in markdown


def test_prediction_results_display_missing_dates(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "performance_predictions", {})
    monkeypatch.setattr(state, "performance_predictions_applied_ascent_m", 0.0)
    monkeypatch.setattr(state, "performance_predictions_analysis_date", None)
    monkeypatch.setattr(state, "performance_predictions_latest_effort", None)
    with (
        patch("ui.performance_predictions_tab.ui.table"),
        patch("ui.performance_predictions_tab.ui.label") as label,
        patch("ui.performance_predictions_tab.ui.row"),
    ):
        predictions._render_prediction_results()

    labels = [call.args[0] for call in label.call_args_list]
    assert "Analysis cutoff: No data" in labels
    assert "Latest relevant effort: No data" in labels


def test_analysis_without_end_or_gps_efforts_uses_current_utc_time() -> None:
    now = datetime(2025, 1, 4, 1, tzinfo=UTC)
    with patch("ui.performance_predictions_tab.datetime") as mocked_datetime:
        mocked_datetime.now.return_value = now
        analysis_date, latest = predictions._analysis_context(pd.DataFrame(), None)

    mocked_datetime.now.assert_called_once_with(UTC)
    assert analysis_date == now.replace(tzinfo=None)
    assert latest is None


@pytest.mark.parametrize(
    ("stale", "loading", "show_stale"),
    [(True, True, False), (True, False, True), (False, False, False)],
)
def test_stale_warning_not_shown_during_calculation(
    monkeypatch: pytest.MonkeyPatch, stale: bool, loading: bool, show_stale: bool
) -> None:
    """Keep the stale warning for pending changes, but hide it during calculation."""
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
    monkeypatch.setattr(state, "performance_predictions_stale", stale)
    monkeypatch.setattr(state, "performance_predictions_loading", loading)
    monkeypatch.setattr(state, "performance_predictions", None)
    monkeypatch.setattr(state, "performance_predictions_input_error", "")
    monkeypatch.setattr(state, "performance_predictions_error", "")
    with (
        patch("ui.performance_predictions_tab.ui") as mocked_ui,
        patch(
            "ui.performance_predictions_tab._render_prediction_feedback",
            side_effect=predictions._render_prediction_feedback.func,
        ),
        patch("ui.performance_predictions_tab._render_methodology"),
    ):
        predictions.render_performance_predictions_tab.func()

    labels = [call.args[0] for call in mocked_ui.label.call_args_list]
    assert any("Results are out of date." in label for label in labels) is show_stale
    assert any("Calculating performance predictions..." in label for label in labels) is loading


@pytest.mark.parametrize(
    ("value", "unit", "expected"),
    [(100, "m", 100.0), (100, "ft", 30.48)],
)
def test_expected_ascent_converts_user_unit_to_metres(
    value: int, unit: str, expected: float
) -> None:
    """D+ input must be converted to the evaluator's canonical metre unit."""
    assert predictions._convert_display_ascent_to_meters(value, unit) == pytest.approx(expected)


@pytest.mark.parametrize(
    "value", [-1, 1.5, "1.5", "1e2", float("nan"), float("inf"), None, "invalid", True]
)
def test_expected_ascent_rejects_invalid_values(value: object) -> None:
    """Only non-negative whole-number D+ values are accepted."""
    with pytest.raises(ValueError, match="non-negative integer"):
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


def _offset_workout(local_end: str) -> dict[str, object]:
    end = datetime.fromisoformat(local_end)
    start = end - timedelta(seconds=1000)
    return {
        "activityType": "Running",
        "startDate": start.replace(tzinfo=None),
        "endDate": local_end,
        "startDateUtc": start.astimezone(UTC).replace(tzinfo=None),
        "endDateUtc": end.astimezone(UTC).replace(tzinfo=None),
        "distance": 4000.0,
        "duration": 1000.0,
        "route": WorkoutRoute(
            [RoutePoint(start + timedelta(seconds=i), 0, 0, speed=4) for i in range(0, 1001, 10)]
        ),
    }


@pytest.mark.parametrize("offset", ["-0500", "+0100"])
def test_date_cutoff_uses_export_local_workout_end_dates(offset: str) -> None:
    """Include the selected local day, and exclude workouts ending on the following day."""
    workouts = pd.DataFrame(
        [
            _offset_workout(f"2025-01-03 20:00:00 {offset}"),
            _offset_workout(f"2025-01-04 00:30:00 {offset}"),
        ]
    )

    evaluations, _, latest = predictions._evaluate_predictions(
        workouts, datetime(2025, 1, 3), 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 1
    assert latest == datetime.fromisoformat(f"2025-01-03T20:00:00{offset}").astimezone(UTC).replace(
        tzinfo=None
    )


def test_date_cutoff_handles_mixed_offsets_without_future_evidence() -> None:
    """A later local date can have an earlier UTC time than an included workout."""
    workouts = pd.DataFrame(
        [
            _offset_workout("2025-01-03T20:00:00-05:00"),
            _offset_workout("2025-01-04T00:30:00+01:00"),
        ]
    )

    evaluations, _, latest = predictions._evaluate_predictions(
        workouts, datetime(2025, 1, 3), 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 1
    assert latest == datetime(2025, 1, 4, 1)


def test_date_cutoff_includes_local_day_boundaries_and_earlier_history() -> None:
    workouts = pd.DataFrame(
        [
            _offset_workout("2024-01-01T12:00:00+01:00"),
            _offset_workout("2025-01-03T00:00:00+01:00"),
            _offset_workout("2025-01-03T23:59:59-05:00"),
            _offset_workout("2025-01-04T00:00:00+01:00"),
        ]
    )

    evaluations, cutoff, latest = predictions._evaluate_predictions(
        workouts, datetime(2025, 1, 3), 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 3
    assert cutoff == datetime(2025, 1, 4, 4, 59, 59, 999999)
    assert latest == datetime(2025, 1, 4, 4, 59, 59)


def test_missing_local_end_uses_utc_date_with_warning(caplog: pytest.LogCaptureFixture) -> None:
    workout = _offset_workout("2025-01-04T00:30:00+01:00")
    workout["endDate"] = "invalid"

    evaluations, _, latest = predictions._evaluate_predictions(
        pd.DataFrame([workout]), datetime(2025, 1, 3), 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 1
    assert latest == datetime(2025, 1, 3, 23, 30)
    assert "Using UTC dates for 1 workouts" in caplog.text


def test_aware_utc_fallback_uses_utc_calendar_date(caplog: pytest.LogCaptureFixture) -> None:
    workout = _offset_workout("2025-01-04T00:30:00+01:00")
    workout["endDate"] = None
    workout["endDateUtc"] = datetime.fromisoformat("2025-01-04T00:30:00+01:00")

    evaluations, cutoff, latest = predictions._evaluate_predictions(
        pd.DataFrame([workout]), datetime(2025, 1, 3), 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 1
    assert cutoff == datetime(2025, 1, 3, 23, 59, 59, 999999)
    assert latest == datetime(2025, 1, 3, 23, 30)
    assert "Using UTC dates for 1 workouts" in caplog.text


def test_missing_date_cutoff_still_anchors_on_latest_gps_effort() -> None:
    workouts = pd.DataFrame(
        [
            _offset_workout("2025-01-03T20:00:00-05:00"),
            _offset_workout("2025-01-04T02:30:00+01:00"),
        ]
    )

    evaluations, cutoff, latest = predictions._evaluate_predictions(
        workouts, None, 0.0, pd.DataFrame()
    )

    assert evaluations[5000].evidence_count == 2
    assert cutoff == latest == datetime(2025, 1, 4, 1, 30)


def test_invalid_ascent_input_marks_results_stale_with_feedback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid input must not retain an apparently current prediction matrix."""
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 25.0)
    monkeypatch.setattr(state, "performance_predictions_input_error", "")
    monkeypatch.setattr(state, "performance_predictions_generation", 0)
    monkeypatch.setattr(state, "performance_predictions_loading", True)
    monkeypatch.setattr(state, "performance_predictions_stale", False)

    with (
        patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh") as full,
        patch("ui.performance_predictions_tab._render_prediction_feedback.refresh") as feedback,
    ):
        predictions._on_ascent_change(SimpleNamespace(value=-5))

    assert state.performance_predictions_expected_ascent_m is None
    assert "non-negative integer" in state.performance_predictions_input_error
    assert state.performance_predictions_stale is True
    assert state.performance_predictions_loading is False
    assert state.performance_predictions_generation == 1
    full.assert_not_called()
    feedback.assert_called_once_with()


def test_valid_ascent_clears_previous_error_and_marks_results_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", None)
    monkeypatch.setattr(state, "performance_predictions_input_error", "previous error")
    monkeypatch.setattr(state, "performance_predictions_generation", 0)
    monkeypatch.setattr(state, "performance_predictions_loading", False)
    monkeypatch.setattr(state, "performance_predictions_stale", False)
    monkeypatch.setattr(state, "performance_predictions_task", None)

    with (
        patch("ui.performance_predictions_tab.get_elevation_unit", return_value="ft"),
        patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh") as full,
        patch("ui.performance_predictions_tab._render_prediction_feedback.refresh") as feedback,
    ):
        predictions._on_ascent_change(SimpleNamespace(value=100))

    assert state.performance_predictions_expected_ascent_m == pytest.approx(30.48)
    assert state.performance_predictions_input_error == ""
    assert state.performance_predictions_stale
    assert state.performance_predictions_generation == 1
    full.assert_not_called()
    feedback.assert_called_once_with()


@pytest.mark.parametrize(("unit", "display"), [("m", 100), ("ft", 328)])
def test_ascent_input_shows_integer_value_and_unit(
    monkeypatch: pytest.MonkeyPatch, unit: str, display: int
) -> None:
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 100.0)
    with (
        patch("ui.performance_predictions_tab.get_elevation_unit", return_value=unit),
        patch("ui.performance_predictions_tab.ui") as ui,
        patch("ui.performance_predictions_tab._render_prediction_feedback"),
        patch("ui.performance_predictions_tab._render_methodology"),
    ):
        predictions.render_performance_predictions_tab.func()

    assert ui.number.call_args.kwargs["value"] == display
    assert ui.number.call_args.kwargs["suffix"] == unit
    assert ui.number.call_args.kwargs["min"] == 0
    assert ui.number.call_args.kwargs["precision"] == 0


def test_methodology_keeps_general_notes_and_left_aligns_markdown() -> None:
    with (
        patch("i18n.core.get_language", return_value="fr"),
        patch("i18n.core._get_translation", return_value=_load_po_translation("fr")),
        patch("ui.performance_predictions_tab.ui") as ui,
    ):
        predictions._render_methodology()

    markdown = ui.markdown.call_args.args[0]
    assert all(line.startswith("- ") for line in markdown.splitlines())
    assert "- Le D+ attendu doit être un entier positif ou nul." in markdown.splitlines()
    assert not any("Riegel" in line or "VDOT" in line for line in markdown.splitlines())
    ui.markdown.return_value.classes.assert_called_once_with("w-full text-left")


def test_enter_in_ascent_field_triggers_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
    with (
        patch("ui.performance_predictions_tab.ui") as ui,
        patch("ui.performance_predictions_tab._render_prediction_feedback"),
        patch("ui.performance_predictions_tab._render_methodology"),
    ):
        predictions.render_performance_predictions_tab.func()

    ui.number.return_value.props.return_value.classes.return_value.on.assert_any_call(
        "keydown.enter", predictions.calculate_performance_predictions
    )


@pytest.mark.asyncio
async def test_calculation_uses_the_integer_displayed_after_unit_conversion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "workouts", WorkoutManager(pd.DataFrame()))
    monkeypatch.setattr(state, "records_by_type", RecordsByType(data={}))
    monkeypatch.setattr(state, "date_range_text", "")
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 100.0)
    for name in (
        "performance_predictions_generation",
        "performance_predictions_loading",
        "performance_predictions_stale",
        "performance_predictions_error",
        "performance_predictions_input_error",
        "performance_predictions",
        "performance_predictions_loaded",
        "performance_predictions_applied_ascent_m",
        "performance_predictions_analysis_date",
        "performance_predictions_latest_effort",
        "performance_predictions_task",
    ):
        monkeypatch.setattr(state, name, getattr(state, name))
    with (
        patch("ui.performance_predictions_tab.get_elevation_unit", return_value="ft"),
        patch(
            "ui.performance_predictions_tab.asyncio.to_thread",
            new=AsyncMock(return_value=({}, datetime(2025, 1, 1), None)),
        ) as worker,
        patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh"),
    ):
        await predictions.calculate_performance_predictions()

    await_args = worker.await_args
    assert await_args is not None
    assert await_args.args[3] == pytest.approx(328 / predictions.METERS_TO_FEET)
    assert state.performance_predictions_applied_ascent_m == pytest.approx(
        328 / predictions.METERS_TO_FEET
    )


@pytest.mark.asyncio
async def test_calculation_does_not_run_without_loaded_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "file_loaded", False)
    with patch("ui.performance_predictions_tab.asyncio.to_thread", new=AsyncMock()) as worker:
        await predictions.calculate_performance_predictions()

    worker.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("invalidate_during_load", [False, True])
async def test_initial_prediction_load_is_deduplicated_and_clears_task(
    monkeypatch: pytest.MonkeyPatch, invalidate_during_load: bool
) -> None:
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "workouts", WorkoutManager(pd.DataFrame()))
    monkeypatch.setattr(state, "records_by_type", RecordsByType(data={}))
    monkeypatch.setattr(state, "date_range_text", "")
    monkeypatch.setattr(state, "performance_predictions_loaded", False)
    monkeypatch.setattr(state, "performance_predictions_stale", False)
    monkeypatch.setattr(state, "performance_predictions_loading", False)
    monkeypatch.setattr(state, "performance_predictions_task", None)
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", 0.0)
    monkeypatch.setattr(state, "performance_predictions_generation", 0)
    monkeypatch.setattr(state, "performance_predictions", None)
    monkeypatch.setattr(state, "performance_predictions_error", "")
    monkeypatch.setattr(state, "performance_predictions_input_error", "")
    monkeypatch.setattr(state, "performance_predictions_applied_ascent_m", None)
    monkeypatch.setattr(state, "performance_predictions_analysis_date", None)
    monkeypatch.setattr(state, "performance_predictions_latest_effort", None)
    started, release = asyncio.Event(), asyncio.Event()
    result = {5000: _evaluation()}
    analysis_date = datetime(2025, 1, 1)

    async def evaluate(*_args: object) -> tuple[dict[int, RaceEvaluation], datetime, None]:
        started.set()
        await release.wait()
        return result, analysis_date, None

    with (
        patch(
            "ui.performance_predictions_tab.asyncio.to_thread", new=AsyncMock(side_effect=evaluate)
        ),
        patch("ui.performance_predictions_tab.render_performance_predictions_tab.refresh"),
    ):
        predictions.schedule_performance_predictions_load()
        task = state.performance_predictions_task
        assert task is not None
        predictions.schedule_performance_predictions_load()
        assert state.performance_predictions_task is task
        await started.wait()
        assert state.performance_predictions_loading
        if invalidate_during_load:
            predictions.invalidate_performance_predictions()
        release.set()
        await task

    if invalidate_during_load:
        assert state.performance_predictions is None
        assert state.performance_predictions_stale
        assert not state.performance_predictions_loaded
    else:
        assert state.performance_predictions == result
        assert state.performance_predictions_analysis_date == analysis_date
        assert state.performance_predictions_loaded
        assert not state.performance_predictions_stale
    assert not state.performance_predictions_loading
    assert state.performance_predictions_task is None


def test_reset_predictions_clears_results_and_invalidates_active_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    initial_values: dict[str, object] = {
        "performance_predictions_generation": 2,
        "performance_predictions": {5000: _evaluation()},
        "performance_predictions_loaded": True,
        "performance_predictions_loading": True,
        "performance_predictions_stale": True,
        "performance_predictions_error": "old error",
        "performance_predictions_input_error": "old input error",
        "performance_predictions_expected_ascent_m": 42.0,
        "performance_predictions_applied_ascent_m": 42.0,
        "performance_predictions_analysis_date": datetime(2025, 1, 1),
        "performance_predictions_latest_effort": datetime(2024, 12, 31),
        "performance_predictions_task": object(),
    }
    for name, value in initial_values.items():
        monkeypatch.setattr(state, name, value)

    predictions.reset_performance_predictions()

    assert state.performance_predictions_generation == 3
    assert state.performance_predictions is None
    assert not state.performance_predictions_loaded
    assert not state.performance_predictions_loading
    assert not state.performance_predictions_stale
    assert state.performance_predictions_error == ""
    assert state.performance_predictions_input_error == ""
    assert state.performance_predictions_expected_ascent_m == 0.0
    assert state.performance_predictions_applied_ascent_m is None
    assert state.performance_predictions_analysis_date is None
    assert state.performance_predictions_latest_effort is None
    assert state.performance_predictions_task is None


@pytest.mark.parametrize(
    ("main_tab", "running_tab"),
    [("summary", "performance_predictions"), ("running", "statistics")],
)
def test_prediction_tab_is_not_rendered_when_inactive(
    monkeypatch: pytest.MonkeyPatch, main_tab: str, running_tab: str
) -> None:
    monkeypatch.setattr(state, "selected_main_tab", main_tab)
    monkeypatch.setattr(state, "selected_running_tab", running_tab)
    with patch("ui.performance_predictions_tab.ui") as ui:
        predictions.render_performance_predictions_tab.func()

    ui.column.assert_not_called()


def test_render_prediction_tab_shows_results_errors_and_method_notes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "performance_predictions", {5000: _evaluation()})
    monkeypatch.setattr(state, "performance_predictions_expected_ascent_m", None)
    monkeypatch.setattr(state, "performance_predictions_applied_ascent_m", 100.0)
    monkeypatch.setattr(state, "performance_predictions_analysis_date", datetime(2025, 1, 1))
    monkeypatch.setattr(state, "performance_predictions_latest_effort", None)
    monkeypatch.setattr(state, "performance_predictions_input_error", "Invalid input")
    monkeypatch.setattr(state, "performance_predictions_error", "Calculation failed")
    monkeypatch.setattr(state, "performance_predictions_stale", False)
    monkeypatch.setattr(state, "performance_predictions_loading", False)

    with (
        patch("ui.performance_predictions_tab.ui") as ui,
        patch(
            "ui.performance_predictions_tab._render_prediction_feedback",
            side_effect=predictions._render_prediction_feedback.func,
        ),
    ):
        predictions.render_performance_predictions_tab.func()

    labels = [call.args[0] for call in ui.label.call_args_list]
    assert "Calculation failed" in labels
    markdown = ui.markdown.call_args.args[0]
    assert "- Only completed running workouts" in markdown
    assert "- Expected ascent must be a non-negative integer." in markdown
    assert ui.number.call_args.kwargs["value"] is None
    ui.badge.assert_called_once_with("Experimental D+ adjustment enabled")
    ui.table.assert_called_once()
    ui.expansion.assert_called_once_with("Methods, evidence, and limitations", icon="info")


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
