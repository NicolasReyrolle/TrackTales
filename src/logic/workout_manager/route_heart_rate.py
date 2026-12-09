"""Attach Apple Health heart-rate samples to GPS route points."""

from dataclasses import replace
from datetime import datetime
from math import isfinite

import numpy as np
import pandas as pd

from logic.workout_manager.workout_route import WorkoutRoute


def normalize_heart_rate_datetime(value: object) -> datetime | None:
    """Return a UTC-naive datetime, or None when the value is invalid."""
    if value is None:
        return None
    if not isinstance(value, (str, int, float, datetime)):
        return None
    try:
        timestamp = pd.Timestamp(value)
    except (TypeError, ValueError):
        return None
    if pd.isna(timestamp):
        return None
    if timestamp.tzinfo is not None:
        timestamp = timestamp.tz_convert("UTC").tz_localize(None)
    return timestamp.to_pydatetime()


def _resolve_time_bounds(
    sample_times: pd.Series,  # type: ignore[type-arg]
    start: datetime,
    end: datetime,
) -> tuple[pd.Series, pd.Timestamp, pd.Timestamp]:  # type: ignore[type-arg]
    """Return (normalised sample_times, start_bound, end_bound) aligned to the same tz."""
    if pd.api.types.is_datetime64_any_dtype(sample_times.dtype):
        if isinstance(sample_times.dtype, pd.DatetimeTZDtype):
            return sample_times, pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")
        return sample_times, pd.Timestamp(start), pd.Timestamp(end)
    converted = pd.to_datetime(sample_times, utc=True, errors="coerce")
    return converted, pd.Timestamp(start, tz="UTC"), pd.Timestamp(end, tz="UTC")


def extract_workout_heart_rate_samples(
    samples: pd.DataFrame,
    start_date: datetime | None,
    end_date: datetime | None,
) -> list[tuple[datetime, float]]:
    """Return valid heart-rate samples whose timestamps fall within the workout bounds."""
    start = normalize_heart_rate_datetime(start_date)
    end = normalize_heart_rate_datetime(end_date)
    if samples.empty or start is None or end is None or start > end:
        return []
    if not {"startDate", "value"}.issubset(samples.columns):
        return []

    sample_times = samples["startDate"]
    sample_times, start_bound, end_bound = _resolve_time_bounds(sample_times, start, end)
    valid = sample_times.between(start_bound, end_bound, inclusive="both")
    extracted = []
    for raw_time, raw_value in zip(sample_times[valid], samples.loc[valid, "value"], strict=True):
        sample_time = normalize_heart_rate_datetime(raw_time)
        if sample_time is None:
            continue
        try:
            heart_rate = float(raw_value)
        except (TypeError, ValueError):
            continue
        if isfinite(heart_rate) and heart_rate > 0:
            extracted.append((sample_time, heart_rate))
    return sorted(extracted, key=lambda sample: sample[0])


class HeartRateSampleIndex:
    """Sorted heart-rate samples with efficient workout-window lookups."""

    def __init__(self, samples: pd.DataFrame) -> None:
        if samples.empty or not {"startDate", "value"}.issubset(samples.columns):
            self._times = pd.DatetimeIndex([], tz="UTC")
            self._values = np.array([], dtype=float)
            return
        times = pd.to_datetime(samples["startDate"], utc=True, errors="coerce")
        values = pd.to_numeric(samples["value"], errors="coerce")
        valid = times.notna() & values.notna() & values.gt(0) & np.isfinite(values)
        ordered = pd.DataFrame({"time": times[valid], "value": values[valid]}).sort_values("time")
        self._times = pd.DatetimeIndex(ordered["time"])
        self._values = ordered["value"].to_numpy(dtype=float)

    def for_workout(
        self, start_date: datetime | None, end_date: datetime | None
    ) -> list[tuple[datetime, float]]:
        start = normalize_heart_rate_datetime(start_date)
        end = normalize_heart_rate_datetime(end_date)
        if start is None or end is None or start > end:
            return []
        first = self._times.searchsorted(pd.Timestamp(start, tz="UTC"), side="left")
        last = self._times.searchsorted(pd.Timestamp(end, tz="UTC"), side="right")
        times = self._times[first:last].tz_convert(None).to_pydatetime()
        values = self._values[first:last].tolist()
        return list(zip(times, values, strict=True))


def annotate_route_with_heart_rate(
    route: WorkoutRoute,
    heart_rate_samples: list[tuple[datetime, float]],
) -> WorkoutRoute:
    """Attach the nearest available heart-rate sample to each route point."""
    if not heart_rate_samples or route.is_empty:
        return route

    samples = sorted(heart_rate_samples, key=lambda sample: sample[0])
    annotated_points = []
    sample_index = 0
    for point in route.points:
        point_time = normalize_heart_rate_datetime(point.time)
        if point_time is None:
            annotated_points.append(point)
            continue
        while sample_index + 1 < len(samples) and samples[sample_index + 1][0] <= point_time:
            sample_index += 1
        closest_index = sample_index
        if sample_index + 1 < len(samples):
            previous_delta = abs((point_time - samples[sample_index][0]).total_seconds())
            next_delta = abs((samples[sample_index + 1][0] - point_time).total_seconds())
            if next_delta < previous_delta:
                closest_index = sample_index + 1
        annotated_points.append(replace(point, heart_rate=samples[closest_index][1]))
    return WorkoutRoute(points=annotated_points)
