"""GPS-segment-based performance predictions UI."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time, timedelta
from math import isfinite
from typing import Any

import pandas as pd
from nicegui import ui

from app_state import get_elevation_unit, state
from i18n import t
from logic.race_time_evaluator import (
    RaceEstimate,
    RaceEvaluation,
    RaceTimeEvaluator,
    race_efforts_from_workouts,
)
from logic.race_time_segments import evaluate_segment_predictions
from ui.css import (
    ASCENT_INPUT_CLASSES,
    ASCENT_INTEGER_INPUT_PROPS,
    LABEL_MUTED_CLASSES,
    MARKDOWN_LEFT_CLASSES,
    PERFORMANCE_PREDICTIONS_COLUMN_CLASSES,
    ROW_LOADING_CLASSES,
    WARNING_BADGE_CLASSES,
    WARNING_BADGE_PROPS,
)
from ui.helpers import format_date_label, format_duration_label
from units import METERS_TO_FEET

_logger = logging.getLogger(__name__)

_INVALID_ASCENT_ERROR = "Expected ascent must be a non-negative integer."
_PREDICTION_METHODS = (
    "recent_pace_baseline",
    "riegel",
    "riegel_p10",
    "vdot",
    "critical_speed",
    "segment_heart_rate",
)
_TARGETS = ((5000, "5 km"), (10000, "10 km"), (21097, "Half marathon"), (42195, "Marathon"))


def _method_label(method: str) -> str:
    labels = {
        "recent_pace_baseline": t("Recent pace baseline"),
        "riegel": t("Riegel (median)"),
        "riegel_p10": t("Riegel p10"),
        "vdot": t("VDOT-style"),
        "critical_speed": t("Critical Speed"),
        "segment_heart_rate": t("Segment heart-rate-conditioned pace"),
    }
    return labels[method]


def _method_tooltip(method: str) -> str:
    descriptions = {
        "recent_pace_baseline": t(
            "Scales the weighted-median recent segment pace to the target distance."
        ),
        "riegel": t("Applies the Riegel formula to each segment, then takes the weighted median."),
        "riegel_p10": t("Uses the recency-weighted 10th percentile of Riegel projections."),
        "vdot": t("Predicts race time from the weighted-median VDOT estimate."),
        "critical_speed": t("Fits critical speed and D-prime from segments at varied distances."),
        "segment_heart_rate": t(
            "Uses heart rates measured on GPS segments to estimate pace at target effort."
        ),
    }
    return descriptions[method]


def _target_label(distance_m: int) -> str:
    labels = {
        5000: t("5 km"),
        10000: t("10 km"),
        21097: t("Half marathon (21,097 m)"),
        42195: t("Marathon (42,195 m)"),
    }
    return labels[distance_m]


def _convert_display_ascent_to_meters(value: object, unit: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError(_INVALID_ASCENT_ERROR)
    if isinstance(value, str) and (not value.isascii() or not value.isdecimal()):
        raise ValueError(_INVALID_ASCENT_ERROR)
    try:
        numeric_value = float(value)
    except (OverflowError, ValueError) as error:
        raise ValueError(_INVALID_ASCENT_ERROR) from error
    if not isfinite(numeric_value) or numeric_value < 0 or not numeric_value.is_integer():
        raise ValueError(_INVALID_ASCENT_ERROR)
    return numeric_value / METERS_TO_FEET if unit == "ft" else numeric_value


def _validate_ascent_meters(value: float | None) -> float:
    if value is None or not isfinite(value) or value < 0:
        raise ValueError(_INVALID_ASCENT_ERROR)
    return value


def _local_end_datetime(value: object) -> datetime | None:
    if isinstance(value, datetime) and not pd.isna(value):
        return value
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value)
        except ValueError:
            return None
    return None


def _workouts_until_local_date(
    workouts: pd.DataFrame, selected_end: datetime
) -> tuple[pd.DataFrame, datetime]:
    local_cutoff = datetime.combine(selected_end.date() + timedelta(days=1), time.min) - timedelta(
        microseconds=1
    )
    included: list[int] = []
    utc_cutoffs: list[datetime] = []
    utc_fallbacks = 0
    for position, row in enumerate(workouts.itertuples(index=False)):
        end = _local_end_datetime(getattr(row, "endDate", None))
        if end is None:
            end = _local_end_datetime(getattr(row, "endDateUtc", None))
            if end is not None:
                if end.tzinfo is not None:
                    end = end.astimezone(UTC).replace(tzinfo=None)
                utc_fallbacks += 1
        if end is None:
            included.append(position)
        elif end.date() <= selected_end.date():
            included.append(position)
            utc_cutoffs.append(local_cutoff - (end.utcoffset() or timedelta()))
    if utc_fallbacks:
        _logger.warning(
            "Using UTC dates for %d workouts without a valid local end timestamp.", utc_fallbacks
        )
    return workouts.iloc[included], max(utc_cutoffs, default=local_cutoff)


def _analysis_context(
    workouts: pd.DataFrame, cutoff: datetime | None
) -> tuple[datetime, datetime | None]:
    minimum_coverage = RaceTimeEvaluator().gps_min_coverage
    # Keep the full export as evidence; the selected range's start is not a prediction cutoff.
    eligible = [
        effort
        for effort in race_efforts_from_workouts(workouts)
        if effort.end is not None
        and effort.start <= effort.end
        and effort.gps_coverage >= minimum_coverage
    ]
    if cutoff is None:
        latest = max((effort.end for effort in eligible if effort.end is not None), default=None)
        return latest or datetime.now(UTC).replace(tzinfo=None), latest

    latest = max(
        (effort.end for effort in eligible if effort.end is not None and effort.end <= cutoff),
        default=None,
    )
    return cutoff, latest


@dataclass
class _CellResult:
    estimate: RaceEstimate | None
    reason: str | None
    elevation_extrapolated: bool
    elevation_unavailable: bool


def _unadjusted_estimate(evaluation: RaceEvaluation, method: str) -> _CellResult:
    estimate = evaluation.estimates.get(method)
    reason = evaluation.limitations[-1] if evaluation.limitations else None
    return _CellResult(estimate, None if estimate is not None else reason, False, False)


def _estimate_for_cell(evaluation: RaceEvaluation, method: str, adjusted: bool) -> _CellResult:
    elevation = evaluation.elevation
    elevation_extrapolated = (
        adjusted
        and elevation is not None
        and elevation.status == "available"
        and elevation.extrapolated
    )
    if not adjusted:
        method_reason = evaluation.unavailable_estimates.get(method)
        if method_reason is not None:
            return _CellResult(None, method_reason, False, False)
        return _unadjusted_estimate(evaluation, method)
    if evaluation.status == "insufficient" and not evaluation.estimates:
        reason = evaluation.limitations[-1] if evaluation.limitations else None
        return _CellResult(None, reason, elevation_extrapolated, False)

    if elevation is None or elevation.status != "available":
        reason = elevation.reason if elevation is not None else "Elevation adjustment unavailable."
        return _CellResult(None, reason, False, True)
    estimate = elevation.adjusted_estimates.get(method)
    if estimate is None:
        return _CellResult(
            None,
            "No adjusted estimate is available for this method.",
            elevation_extrapolated,
            False,
        )
    return _CellResult(estimate, None, elevation_extrapolated, False)


def _elevation_unavailable_explanation(reason: str | None) -> str:
    reason_text = (reason or "").lower()
    if "variation" in reason_text or "vary independently" in reason_text:
        return t("Elevation calibration requires more variation in ascent relative to distance.")
    if "non-positive" in reason_text or "invalid" in reason_text:
        return t("The D+ calibration produced an invalid result.")
    if "insufficient distance" in reason_text or "extrapolation" in reason_text:
        return t("The D+ adjustment is outside the range supported by the evidence.")
    if "no comparable candidate" in reason_text:
        return t("No adjusted estimate is available for this method and distance.")
    if any(word in reason_text for word in ("known ascent", "insufficient", "effort", "weights")):
        return t("The experimental D+ model lacks sufficient valid ascent calibration evidence.")
    return t("The experimental D+ calibration is unavailable.")


def _unavailable_explanation(method: str, reason: str | None, adjusted: bool) -> str:
    reason_text = (reason or "").lower()
    if adjusted:
        if "no adjusted estimate" in reason_text:
            return t("No adjusted estimate is available for this method and distance.")
        if "extrapolation" in reason_text:
            return t("The available distance evidence exceeds this method's extrapolation limit.")
        return t("Insufficient qualifying GPS-segment evidence for this distance.")
    if method == "segment_heart_rate":
        return t(
            "Requires valid heart-rate observations on GPS segments; "
            "workout-average HR is not substituted."
        )
    if method == "critical_speed":
        return t(
            "Requires enough distinct GPS-segment distances and workouts "
            "within its extrapolation limit."
        )
    if "extrapolation" in reason_text or "distance" in reason_text:
        return t("The available distance evidence exceeds this method's extrapolation limit.")
    return t("Insufficient qualifying GPS-segment evidence for this distance.")


def _format_cell(evaluation: RaceEvaluation, method: str, adjusted: bool) -> tuple[str, str]:
    cell = _estimate_for_cell(evaluation, method, adjusted)
    if cell.estimate is None:
        explanation = (
            _elevation_unavailable_explanation(cell.reason)
            if cell.elevation_unavailable
            else _unavailable_explanation(method, cell.reason, adjusted)
        )
        details = [t("Unavailable: {reason}", reason=explanation)]
        if cell.elevation_extrapolated:
            details.append(t("Elevation extrapolation"))
        return "-", " | ".join(details)

    details = [t("Evidence: {count} qualifying efforts", count=str(evaluation.evidence_count))]
    if cell.estimate.extrapolated:
        details.append(t("Model extrapolation"))
    if cell.elevation_extrapolated:
        details.append(t("Elevation extrapolation"))
    return format_duration_label(cell.estimate.predicted_seconds), " | ".join(details)


def _build_table_rows(
    evaluations: dict[int, RaceEvaluation], adjusted: bool
) -> list[dict[str, str]]:
    rows = []
    for method in _PREDICTION_METHODS:
        row = {"method": _method_label(method), "method_tooltip": _method_tooltip(method)}
        for distance, _ in _TARGETS:
            evaluation = evaluations.get(distance)
            value, tooltip = (
                _format_cell(evaluation, method, adjusted)
                if evaluation is not None
                else ("-", t("Unavailable: {reason}", reason=t("No evaluation is available.")))
            )
            row[str(distance)] = value
            row[f"{distance}_tooltip"] = tooltip
        rows.append(row)
    return rows


def _on_ascent_change(event: Any) -> None:
    try:
        state.performance_predictions_expected_ascent_m = _convert_display_ascent_to_meters(
            event.value, get_elevation_unit()
        )
        state.performance_predictions_input_error = ""
    except ValueError:
        state.performance_predictions_expected_ascent_m = None
        state.performance_predictions_input_error = _INVALID_ASCENT_ERROR
    invalidate_performance_predictions()


def invalidate_performance_predictions() -> None:
    """Mark results stale after the global date range changes."""
    state.performance_predictions_generation += 1
    state.performance_predictions_loading = False
    state.performance_predictions_stale = True
    state.performance_predictions_task = None
    _render_prediction_feedback.refresh()


def reset_performance_predictions() -> None:
    """Reset predictions when a different export is loaded."""
    state.performance_predictions_generation += 1
    state.performance_predictions = None
    state.performance_predictions_loaded = False
    state.performance_predictions_loading = False
    state.performance_predictions_stale = False
    state.performance_predictions_error = ""
    state.performance_predictions_input_error = ""
    state.performance_predictions_expected_ascent_m = 0.0
    state.performance_predictions_applied_ascent_m = None
    state.performance_predictions_analysis_date = None
    state.performance_predictions_latest_effort = None
    state.performance_predictions_task = None


def _evaluate_predictions(
    workouts: pd.DataFrame,
    selected_end: datetime | None,
    expected_ascent_m: float,
    heart_rate_samples: pd.DataFrame,
) -> tuple[dict[int, RaceEvaluation], datetime, datetime | None]:
    cutoff = None
    if selected_end is not None:
        workouts, cutoff = _workouts_until_local_date(workouts, selected_end)
    analysis_date, latest_effort = _analysis_context(workouts, cutoff)
    evaluations = evaluate_segment_predictions(
        workouts,
        analysis_date,
        expected_ascent_m,
        heart_rate_samples,
    )
    return evaluations, analysis_date, latest_effort


async def calculate_performance_predictions() -> None:
    """Evaluate the current D+ input against all historical evidence up to the cutoff."""
    if not state.file_loaded:
        return
    try:
        _validate_ascent_meters(state.performance_predictions_expected_ascent_m)
        expected_ascent_m = _convert_display_ascent_to_meters(
            _display_ascent_value(), get_elevation_unit()
        )
    except ValueError:
        message = t(_INVALID_ASCENT_ERROR)
        state.performance_predictions_input_error = _INVALID_ASCENT_ERROR
        ui.notify(message, type="negative")
        render_performance_predictions_tab.refresh()
        return

    workouts = state.workouts.get_workouts().copy()
    selected_end = state.end_date
    heart_rate_samples = state.records_by_type.heart_rate()
    state.performance_predictions_generation += 1
    generation = state.performance_predictions_generation
    state.performance_predictions_loading = True
    state.performance_predictions_stale = True
    state.performance_predictions_error = ""
    state.performance_predictions_input_error = ""
    render_performance_predictions_tab.refresh()

    try:
        results, analysis_date, latest_effort = await asyncio.to_thread(
            _evaluate_predictions,
            workouts,
            selected_end,
            expected_ascent_m,
            heart_rate_samples,
        )
    except Exception:
        _logger.exception("Failed to calculate performance predictions")
        if generation == state.performance_predictions_generation:
            state.performance_predictions_error = t(
                "Could not calculate predictions. See the application log for details."
            )
            ui.notify(state.performance_predictions_error, type="negative")
    else:
        if generation == state.performance_predictions_generation:
            state.performance_predictions = results
            state.performance_predictions_loaded = True
            state.performance_predictions_stale = False
            state.performance_predictions_applied_ascent_m = expected_ascent_m
            state.performance_predictions_analysis_date = analysis_date
            state.performance_predictions_latest_effort = latest_effort
    finally:
        if generation == state.performance_predictions_generation:
            state.performance_predictions_loading = False
            current_task = asyncio.current_task()
            if state.performance_predictions_task is current_task:
                state.performance_predictions_task = None
            render_performance_predictions_tab.refresh()


def schedule_performance_predictions_load() -> None:
    """Schedule the default unadjusted evaluation when the tab is first opened."""
    if (
        not state.file_loaded
        or state.performance_predictions_loaded
        or state.performance_predictions_stale
        or state.performance_predictions_loading
    ):
        return
    task = state.performance_predictions_task
    if task is not None and not task.done():
        return
    state.performance_predictions_task = asyncio.create_task(calculate_performance_predictions())


@ui.refreshable
def render_performance_predictions_tab() -> None:
    """Render the prediction matrix, controls, and experimental-method notes."""
    if (
        state.selected_main_tab != "running"
        or state.selected_running_tab != "performance_predictions"
    ):
        return

    with ui.column().classes(PERFORMANCE_PREDICTIONS_COLUMN_CLASSES):
        ui.label(
            t(
                "Indicative estimates from imported running GPS segments; they are not "
                "validated race-time guarantees."
            )
        ).classes(LABEL_MUTED_CLASSES)

        with ui.row().classes(ROW_LOADING_CLASSES):
            number = (
                ui.number(
                    label=t("Expected total positive elevation gain (D+)"),
                    value=_display_ascent_value(),
                    on_change=_on_ascent_change,
                    min=0,
                    precision=0,
                    step=1,
                    suffix=get_elevation_unit(),
                )
                .props(ASCENT_INTEGER_INPUT_PROPS)
                .classes(ASCENT_INPUT_CLASSES)
            )
            number.on(
                "beforeinput",
                js_handler=(
                    "(event) => { if (event.inputType.startsWith('insert') && "
                    "event.data !== null && !/^[0-9]+$/.test(event.data)) event.preventDefault(); }"
                ),
            )
            number.on(
                "paste",
                js_handler=(
                    "(event) => { if (!/^[0-9]+$/.test(event.clipboardData.getData('text'))) "
                    "event.preventDefault(); }"
                ),
            )
            number.on(
                "drop",
                js_handler=(
                    "(event) => { if (!/^[0-9]+$/.test(event.dataTransfer.getData('text'))) "
                    "event.preventDefault(); }"
                ),
            )
            number.on("keydown.enter", calculate_performance_predictions)
            number.bind_enabled_from(state, "file_loaded")
            ui.button(t("Calculate"), on_click=calculate_performance_predictions).bind_enabled_from(
                state, "performance_predictions_loading", backward=lambda loading: not loading
            )
        _render_prediction_feedback()
        _render_methodology()


@ui.refreshable
def _render_prediction_feedback() -> None:
    if state.performance_predictions_stale and not state.performance_predictions_loading:
        ui.label(
            t("Results are out of date. Select Calculate to apply the current D+ and date range.")
        ).classes(LABEL_MUTED_CLASSES)
    if state.performance_predictions_loading:
        with ui.row().classes(ROW_LOADING_CLASSES):
            ui.spinner(size="lg")
            ui.label(t("Calculating performance predictions..."))
    if state.performance_predictions_error:
        ui.label(state.performance_predictions_error).classes(LABEL_MUTED_CLASSES)
    if state.performance_predictions is not None:
        _render_prediction_results()


def _display_ascent_value() -> int | None:
    value = state.performance_predictions_expected_ascent_m
    if value is None:
        return None
    return round(value * METERS_TO_FEET if get_elevation_unit() == "ft" else value)


def _render_prediction_results() -> None:
    evaluations = state.performance_predictions or {}
    applied_ascent = state.performance_predictions_applied_ascent_m or 0.0
    adjusted = applied_ascent > 0

    analysis_date = state.performance_predictions_analysis_date
    latest_effort = state.performance_predictions_latest_effort
    with ui.row().classes("items-center gap-4"):
        ui.label(
            t(
                "Analysis cutoff: {date}",
                date=format_date_label(analysis_date)
                if analysis_date is not None
                else t("No data"),
            )
        ).classes(LABEL_MUTED_CLASSES)
        ui.label(
            t(
                "Latest relevant effort: {date}",
                date=format_date_label(latest_effort)
                if latest_effort is not None
                else t("No data"),
            )
        ).classes(LABEL_MUTED_CLASSES)
    if adjusted:
        badge = ui.badge(t("Experimental D+ adjustment enabled"))
        badge.props(WARNING_BADGE_PROPS)
        badge.classes(WARNING_BADGE_CLASSES)

    columns = [
        {"name": "method", "label": t("GPS-segment method"), "field": "method", "align": "left"}
    ]
    columns.extend(
        {
            "name": str(distance),
            "label": _target_label(distance),
            "field": str(distance),
            "align": "center",
        }
        for distance, _ in _TARGETS
    )
    table = ui.table(
        columns=columns, rows=_build_table_rows(evaluations, adjusted), row_key="method"
    )
    table.add_slot(
        "body-cell-method",
        '<q-td :props="props" tabindex="0">'
        "{{ props.value }} "
        '<q-icon name="info" color="primary" size="xs" tabindex="0" '
        ':aria-label="props.row.method_tooltip">'
        "<q-tooltip>{{ props.row.method_tooltip }}</q-tooltip>"
        "</q-icon>"
        "</q-td>",
    )
    for distance, _ in _TARGETS:
        table.add_slot(
            f"body-cell-{distance}",
            '<q-td :props="props" tabindex="0" '
            ":aria-label=\"props.value + ': ' + props.row[props.col.name + '_tooltip']\">"
            "{{ props.value }}"
            "<q-tooltip>{{ props.row[props.col.name + '_tooltip'] }}</q-tooltip>"
            "</q-td>",
        )


def _render_methodology() -> None:
    notes = [
        t(
            "Only completed running workouts with sufficient GPS coverage contribute. "
            "Fast training segments are not proof of an all-out effort."
        ),
        t(
            "All eligible history before the analysis date is retained and recency-weighted. "
            "The start of the selected date range does not discard older evidence."
        ),
        t(
            "The selected range's end sets the cutoff in export-local dates; "
            "its start does not exclude earlier history."
        ),
        t(
            "Older exports do not measure current condition in real time. Weather is not "
            "corrected, and total ascent cannot describe a full course profile."
        ),
        t(
            "The D+ adjustment is experimental and depends on sufficient comparable ascent "
            "evidence; extrapolated or unavailable cells are shown explicitly."
        ),
        t("Expected ascent must be a non-negative integer."),
    ]
    with ui.expansion(t("Methods, evidence, and limitations"), icon="info"):
        ui.markdown("\n".join(f"- {note}" for note in notes)).classes(MARKDOWN_LEFT_CLASSES)
