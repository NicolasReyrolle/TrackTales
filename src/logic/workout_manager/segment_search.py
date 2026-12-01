"""Helpers for selecting best segments across individual GPS traces."""

from datetime import datetime
from typing import Any

from logic.constants import ELEVATION_SMOOTHING_WINDOW

from .workout_route import WorkoutRoute


def find_fastest_segment_indices(
    route_traces: list[WorkoutRoute], distance_m: float, distance_scale_factor: float
) -> tuple[WorkoutRoute, int, int] | None:
    """Return the exact fastest segment's trace and bounding point indices."""
    best: tuple[WorkoutRoute, int, int] | None = None
    best_duration: float | None = None
    for route_trace in route_traces:
        indices = route_trace._find_fastest_segment_indices(distance_m, distance_scale_factor)
        if indices is None:
            continue
        start_idx, end_idx = indices
        duration = (
            route_trace.points[end_idx].time - route_trace.points[start_idx].time
        ).total_seconds()
        if best_duration is None or duration < best_duration:
            best = (route_trace, start_idx, end_idx)
            best_duration = duration
    return best


def build_segment_row(
    workout_start: datetime, distance: int, window: tuple[WorkoutRoute, int, int]
) -> list[Any]:
    """Build a segment row with filtered elevation estimates."""
    trace, start_idx, end_idx = window
    points = trace.points[start_idx : end_idx + 1]
    start, end = points[0], points[-1]
    # A full-width median on a short segment erases much of a sustained climb.
    smoothing_window = (
        1 if len(points) <= ELEVATION_SMOOTHING_WINDOW else ELEVATION_SMOOTHING_WINDOW
    )
    gain = WorkoutRoute(points).estimated_elevation_gain_m(smoothing_window=smoothing_window)
    # Reversing the profile applies the same noise filter to descents.
    loss = WorkoutRoute(list(reversed(points))).estimated_elevation_gain_m(
        smoothing_window=smoothing_window
    )
    return [
        workout_start,
        distance,
        (end.time - start.time).total_seconds(),
        start.time,
        end.time,
        end.altitude - start.altitude,
        gain,
        loss,
    ]
