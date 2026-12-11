"""Heart-rate sample selection and GPS route enrichment."""

from datetime import UTC, datetime, timedelta, timezone
from typing import cast

import pandas as pd
import pytest

from logic.workout_manager.route_heart_rate import (
    HeartRateSampleIndex,
    annotate_route_with_heart_rate,
    extract_workout_heart_rate_samples,
    normalize_heart_rate_datetime,
)
from logic.workout_manager.workout_route import RoutePoint, WorkoutRoute


@pytest.mark.parametrize("timestamps", ["string", "naive", "aware"])
def test_workout_samples_use_utc_bounds_and_ignore_invalid_values(timestamps: str) -> None:
    start = datetime(2025, 6, 1, 10, tzinfo=UTC)
    sample_times = [
        "2025-06-01T10:10:00+00:00",
        "2025-06-01T10:00:00+00:00",
        "2025-06-01T10:05:00+00:00",
        "2025-06-01T10:06:00+00:00",
        "2025-06-01T10:07:00+00:00",
        "2025-06-01T10:11:00+00:00",
    ]
    samples = pd.DataFrame(
        {"startDate": sample_times, "value": [160, 120, "invalid", -1, float("inf"), 180]}
    )
    if timestamps != "string":
        converted_times = pd.to_datetime(samples["startDate"], utc=True)
        if timestamps == "naive":
            converted_times = converted_times.dt.tz_localize(None)
        samples["startDate"] = converted_times
    expected_times = [
        start.replace(tzinfo=None),
        (start + timedelta(minutes=10)).replace(tzinfo=None),
    ]
    local_start = start.astimezone(timezone(timedelta(hours=2)))
    end = local_start + timedelta(minutes=10)

    extracted = extract_workout_heart_rate_samples(samples, local_start, end)
    indexed = HeartRateSampleIndex(samples).for_workout(local_start, end)

    assert [time for time, _ in extracted] == expected_times
    assert [time for time, _ in indexed] == expected_times
    assert [value for _, value in extracted] == pytest.approx([120, 160])
    assert [value for _, value in indexed] == pytest.approx([120, 160])


def test_sample_extraction_rejects_missing_columns_or_invalid_bounds() -> None:
    start = datetime(2025, 6, 1)
    samples = pd.DataFrame({"startDate": [start], "value": [120]})

    assert extract_workout_heart_rate_samples(samples.drop(columns="value"), start, start) == []
    assert extract_workout_heart_rate_samples(samples, None, start) == []
    assert extract_workout_heart_rate_samples(samples, start + timedelta(seconds=1), start) == []
    assert HeartRateSampleIndex(samples.drop(columns="value")).for_workout(start, start) == []
    assert HeartRateSampleIndex(samples).for_workout(start + timedelta(seconds=1), start) == []


@pytest.mark.parametrize("value", [None, object(), "not a timestamp", pd.NaT])
def test_heart_rate_datetime_normalization_rejects_invalid_values(value: object) -> None:
    assert normalize_heart_rate_datetime(value) is None


def test_empty_index_and_route_enrichment_are_no_ops() -> None:
    start = datetime(2025, 6, 1)
    route = WorkoutRoute([])
    invalid_time_point = RoutePoint(cast(datetime, pd.NaT), 0, 0)

    assert HeartRateSampleIndex(pd.DataFrame()).for_workout(start, start) == []
    assert annotate_route_with_heart_rate(route, []) is route
    assert annotate_route_with_heart_rate(route, [(start, 120.0)]) is route
    enriched = annotate_route_with_heart_rate(WorkoutRoute([invalid_time_point]), [(start, 120.0)])
    assert enriched.points[0] is invalid_time_point


def test_route_enrichment_uses_nearest_sample_and_preserves_altitude_availability() -> None:
    start = datetime(2025, 6, 1, tzinfo=UTC)
    route = WorkoutRoute(
        [
            RoutePoint(start + timedelta(seconds=seconds), 0, 0, altitude_available=False)
            for seconds in (0, 5, 9)
        ]
    )
    samples = [
        ((start + timedelta(seconds=10)).replace(tzinfo=None), 160.0),
        (start.replace(tzinfo=None), 120.0),
    ]

    enriched = annotate_route_with_heart_rate(route, samples)

    assert [point.heart_rate for point in enriched.points] == pytest.approx([120, 120, 160])
    assert all(not point.altitude_available for point in enriched.points)
    assert all(point.heart_rate is None for point in route.points)
