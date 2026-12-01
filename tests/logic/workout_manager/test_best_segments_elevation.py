"""Elevation estimates for the selected best-segment window."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from logic.workout_manager import WorkoutManager
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute
from ui.best_segments import _build_distance_group_row


def _route(altitudes: list[float], available: list[bool] | None = None) -> WorkoutRoute:
    start = datetime(2025, 1, 1, tzinfo=UTC)
    return WorkoutRoute(
        points=[
            RoutePoint(
                time=start + timedelta(seconds=index),
                latitude=0,
                longitude=0,
                altitude=altitude,
                speed=5,
                altitude_available=available[index] if available is not None else True,
            )
            for index, altitude in enumerate(altitudes)
        ]
    )


def _best(route: WorkoutRoute, distance: int) -> pd.Series:
    manager = WorkoutManager(
        pd.DataFrame(
            [{"activityType": "Running", "startDate": pd.Timestamp("2025-01-01"), "route": route}]
        )
    )
    return manager.get_best_segments(topn=1, distances=[distance]).iloc[0]


def test_segment_elevation_is_filtered_and_bounded_by_selected_window() -> None:
    route = _route([200.0] * 10 + [100.0] * 10 + [110.0] * 10 + [100.0] * 10 + [300.0] * 10)
    result = _best(route, 145)
    # All windows have equal duration, so the first selected window ends at index 29.
    assert result["elevation_change_m"] == pytest.approx(-90.0)
    assert result["elevation_gain_m"] == pytest.approx(10.0)
    assert result["elevation_loss_m"] == pytest.approx(100.0)


def test_missing_altitude_does_not_create_an_artificial_climb_or_descent() -> None:
    altitudes = [100.0] * 10 + [0.0] * 10 + [200.0] * 10
    available = [True] * 10 + [False] * 10 + [True] * 10
    result = _best(_route(altitudes, available), 145)
    assert result["elevation_gain_m"] == pytest.approx(0.0)
    assert result["elevation_loss_m"] == pytest.approx(0.0)


def test_climb_and_descent_are_reported_when_net_change_is_zero() -> None:
    result = _best(_route([100.0] * 10 + [110.0] * 10 + [100.0] * 10), 145)
    assert result["elevation_change_m"] == pytest.approx(0.0)
    assert result["elevation_gain_m"] == pytest.approx(10.0)
    assert result["elevation_loss_m"] == pytest.approx(10.0)


@pytest.mark.parametrize("point_count", range(2, 10))
@pytest.mark.parametrize("direction", [1, -1])
def test_sparse_segment_preserves_sustained_elevation_change(
    point_count: int, direction: int
) -> None:
    route = _route([100.0 + direction * 5.0 * index for index in range(point_count)])
    start = route.points[0].time
    route.points = [
        replace(point, time=start + timedelta(seconds=index * 5))
        for index, point in enumerate(route.points)
    ]
    result = _best(route, (point_count - 1) * 25)
    change = direction * 5.0 * (point_count - 1)
    assert result["elevation_change_m"] == pytest.approx(change)
    assert result["elevation_gain_m"] == pytest.approx(max(change, 0.0))
    assert result["elevation_loss_m"] == pytest.approx(max(-change, 0.0))


def test_sparse_segment_still_filters_small_elevation_noise() -> None:
    result = _best(_route([100.0, 101.0, 99.0, 101.0, 100.0]), 20)
    assert result["elevation_gain_m"] == pytest.approx(0.0)
    assert result["elevation_loss_m"] == pytest.approx(0.0)


def test_noise_and_duplicate_endpoint_timestamps_do_not_inflate_elevation() -> None:
    route = _route([100.0, 100.8, 99.9, 100.7, 100.1] * 6)
    route.points.append(replace(route.points[-1], altitude=300.0))
    result = _best(route, 145)
    assert result["elevation_gain_m"] == pytest.approx(0.0)
    assert result["elevation_loss_m"] == pytest.approx(0.0)


def test_segment_without_altitude_has_no_cumulative_estimates() -> None:
    result = _best(_route([0.0] * 30, [False] * 30), 145)
    assert pd.isna(result["elevation_gain_m"])
    assert pd.isna(result["elevation_loss_m"])


def test_parent_and_runner_up_format_cumulative_elevation_and_missing_values() -> None:
    records = [
        SimpleNamespace(
            startDate=pd.Timestamp("2025-01-01"),
            distance=1000,
            duration_s=300,
            elevation_change_m=1.0,
            elevation_gain_m=3.048,
            elevation_loss_m=1.524,
        ),
        SimpleNamespace(
            startDate=pd.Timestamp("2025-01-02"),
            distance=1000,
            duration_s=310,
            elevation_change_m=0.0,
            elevation_gain_m=None,
            elevation_loss_m=float("nan"),
        ),
    ]
    row = _build_distance_group_row(records, "en", "mi", "ft")
    assert row is not None
    assert row["elevation_gain"] == "10.0 ft"
    assert row["elevation_loss"] == "5.0 ft"
    assert row["children"][0]["elevation_gain"] == "–"
    assert row["children"][0]["elevation_loss"] == "–"
