"""Summary tab rendering helpers."""

from collections.abc import Callable
from typing import Any

from nicegui import ui

from app_state import state
from i18n import t
from ui.helpers import (
    format_date_label,
    format_duration_label,
    format_float,
    format_hours_minutes_from_seconds,
    format_integer,
    parse_float,
)


def _record_tooltip(details: dict[str, Any], language_code: str) -> str:
    date_value = details.get("date")
    date_str = format_date_label(date_value, language_code) if date_value is not None else None
    duration_float = parse_float(details.get("duration"))
    duration_str = format_duration_label(duration_float) if duration_float is not None else None
    return date_str or duration_str or t("No data")


def set_longest_metric_from_details(
    metric_key: str,
    details: dict[str, Any] | None,
    language_code: str,
    details_value_key: str = "distance",
    value_divisor: float = 1.0,
    decimal_places: int = 1,
    round_to_int: bool = False,
    display_as_hours_minutes: bool = False,
) -> None:
    """Set one personal-record metric display/tooltip from details."""
    metrics: dict[str, int | float] = state.metrics
    metrics_display: dict[str, str] = state.metrics_display
    metrics_tooltip: dict[str, str] = state.metrics_tooltip
    metrics_workout_index: dict[str, object | None] = state.metrics_workout_index
    metrics[metric_key] = 0.0
    metrics_display[metric_key] = format_float(0.0)
    metrics_workout_index[metric_key] = None

    if details is None:
        metrics_tooltip[metric_key] = t("No data")
        return

    if value_divisor == 0:
        raise ValueError(f"value_divisor must not be zero for metric '{metric_key}'")

    value_float = parse_float(details.get(details_value_key)) or 0.0
    value_for_display = value_float / value_divisor
    metrics_workout_index[metric_key] = details.get("workout_index")

    if display_as_hours_minutes:
        metrics[metric_key] = value_float
        metrics_display[metric_key] = format_hours_minutes_from_seconds(value_float)
    elif round_to_int:
        rounded_value = int(round(value_for_display))
        metrics[metric_key] = rounded_value
        metrics_display[metric_key] = format_integer(rounded_value)
    else:
        metrics[metric_key] = value_for_display
        metrics_display[metric_key] = format_float(value_for_display, decimal_places=decimal_places)

    metrics_tooltip[metric_key] = _record_tooltip(details, language_code)


def render_summary_tab(
    *,
    dist_unit: str,
    elev_unit: str,
    stat_card_fn: Callable[..., Any],
    build_workout_rows_fn: Callable[..., list[dict[str, Any]]],
    create_workout_detail_modal_fn: Callable[[list[dict[str, Any]]], Callable[[int], None]],
    row_centered_classes: str,
) -> None:
    """Render the overview summary tab content."""

    def _open_record_metric(metric_key: str) -> None:
        workout_index = state.metrics_workout_index.get(metric_key)
        if workout_index is None:
            return
        full_rows = build_workout_rows_fn(
            activity_type="All",
            skip_range_filters=True,
        )
        row_index_by_workout_index: dict[object, int] = {}
        for idx, row_workout_index in enumerate(row.get("workout_index") for row in full_rows):
            if (
                row_workout_index is not None
                and row_workout_index not in row_index_by_workout_index
            ):
                row_index_by_workout_index[row_workout_index] = idx
        row_index = row_index_by_workout_index.get(workout_index)
        if row_index is None:
            return
        open_detail = create_workout_detail_modal_fn(full_rows)
        open_detail(row_index)

    with ui.row().classes(row_centered_classes):
        stat_card_fn(t("Count"), state.metrics_display, "count")
        stat_card_fn(t("Distance"), state.metrics_display, "distance", dist_unit)
        stat_card_fn(t("Duration"), state.metrics_display, "duration", "h")
        stat_card_fn(t("Elevation"), state.metrics_display, "elevation", elev_unit)
        stat_card_fn(t("Calories"), state.metrics_display, "calories", "kcal")
    with ui.row().classes(row_centered_classes):
        stat_card_fn(
            t("Longest Run"),
            state.metrics_display,
            "longest_run",
            dist_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="longest_run",
            on_click=lambda: _open_record_metric("longest_run"),
        )
        stat_card_fn(
            t("Longest Walk/Hike"),
            state.metrics_display,
            "longest_walk",
            dist_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="longest_walk",
            on_click=lambda: _open_record_metric("longest_walk"),
        )
        stat_card_fn(
            t("Most Elevation (Run)"),
            state.metrics_display,
            "most_elevation_run",
            elev_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="most_elevation_run",
            on_click=lambda: _open_record_metric("most_elevation_run"),
        )
        stat_card_fn(
            t("Most Elevation (Walk/Hike)"),
            state.metrics_display,
            "most_elevation_walk",
            elev_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="most_elevation_walk",
            on_click=lambda: _open_record_metric("most_elevation_walk"),
        )
    with ui.row().classes(row_centered_classes):
        stat_card_fn(
            t("Longest Cycling"),
            state.metrics_display,
            "longest_cycling",
            dist_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="longest_cycling",
            on_click=lambda: _open_record_metric("longest_cycling"),
        )
        stat_card_fn(
            t("Longest Swim"),
            state.metrics_display,
            "longest_swim",
            dist_unit,
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="longest_swim",
            on_click=lambda: _open_record_metric("longest_swim"),
        )
        stat_card_fn(
            t("Longest Duration Workout"),
            state.metrics_display,
            "longest_duration_workout",
            "",
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="longest_duration_workout",
            on_click=lambda: _open_record_metric("longest_duration_workout"),
        )
        stat_card_fn(
            t("Most Calories Workout"),
            state.metrics_display,
            "most_calories_workout",
            "kcal",
            tooltip_ref=state.metrics_tooltip,
            tooltip_key="most_calories_workout",
            on_click=lambda: _open_record_metric("most_calories_workout"),
        )
