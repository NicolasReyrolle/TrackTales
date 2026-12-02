"""Separate GPS-segment evidence for historical race-time comparisons."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from math import isfinite

import pandas as pd

from logic.constants import (
    RACE_FAST_SEGMENT_QUANTILE,
    RACE_TARGET_DISTANCES_M,
    RACE_TARGET_TOLERANCE_FRACTIONS,
)
from logic.race_time_evaluator import (
    BacktestCase,
    RaceEffort,
    RaceEstimate,
    RaceEvaluation,
    RaceTimeEvaluator,
    _race_effort_from_workout,
    race_efforts_from_workouts,
)
from logic.workout_manager.segment_search import build_segment_row, find_fastest_segment_indices
from logic.workout_manager.segments import WorkoutManagerSegmentsMixin
from logic.workout_manager.workout_route import WorkoutRoute


class _SegmentEvaluator(RaceTimeEvaluator):
    def _candidate_estimates(
        self, recent: list[RaceEffort], target_distance_m: float, evaluation_date: datetime
    ) -> dict[str, RaceEstimate]:
        estimates = super()._candidate_estimates(recent, target_distance_m, evaluation_date)
        predicted = self._weighted_quantile(
            self._riegel_projections(recent, target_distance_m),
            self._recency_weights(recent, evaluation_date),
            RACE_FAST_SEGMENT_QUANTILE,
        )
        if predicted > 0:
            estimates["riegel_p10"] = RaceEstimate(predicted, "riegel_p10")
        return estimates


@dataclass(frozen=True)
class _SegmentSource:
    effort: RaceEffort
    traces: list[WorkoutRoute]
    distance_scale: float


def _utc_naive(timestamp: datetime) -> datetime:
    return timestamp.astimezone(UTC).replace(tzinfo=None) if timestamp.tzinfo else timestamp


def _clip_traces(traces: list[WorkoutRoute], effort: RaceEffort) -> list[WorkoutRoute]:
    if effort.end is None:
        return []
    start = _utc_naive(effort.start)
    end = _utc_naive(effort.end)
    clipped = []
    for trace in traces:
        points = [point for point in trace.points if start <= _utc_naive(point.time) <= end]
        if len(points) >= 2:
            clipped.append(WorkoutRoute(points))
    return clipped


def _segment_sources(workouts: pd.DataFrame, evaluator: RaceTimeEvaluator) -> list[_SegmentSource]:
    required = {"activityType", "startDate", "distance", "duration"}
    if not required.issubset(workouts.columns):
        return []
    running = workouts[
        workouts["activityType"].fillna("").astype(str).str.contains(r"\brunning\b", case=False)
    ]
    manager = WorkoutManagerSegmentsMixin()
    sources = []
    for row in running.itertuples(index=False):
        effort = _race_effort_from_workout(row)
        if (
            effort is None
            or not evaluator._valid_effort(effort)
            or effort.end is None
            or effort.end < effort.start
        ):
            continue
        traces = _clip_traces(manager._extract_route_traces(row), effort)
        if not traces:
            continue
        coverage = WorkoutRoute.calculate_time_coverage(traces, effort.duration_s)
        if coverage is None or coverage < evaluator.gps_min_coverage:
            continue
        effort = replace(effort, gps_coverage=coverage)
        distance = sum(trace.distance_meters for trace in traces)
        scale = manager._get_run_distance_scale_factor(row, traces, effort.distance_m, distance)
        sources.append(_SegmentSource(effort, traces, scale))
    return sources


def _segment_effort(source: _SegmentSource, distance_m: float) -> RaceEffort | None:
    if source.effort.distance_m < distance_m:
        return None
    window = find_fastest_segment_indices(source.traces, distance_m, source.distance_scale)
    if window is None:
        return None
    trace, start_idx, end_idx = window
    duration = (trace.points[end_idx].time - trace.points[start_idx].time).total_seconds()
    if not isfinite(duration) or duration <= 0:
        return None
    segment = build_segment_row(source.effort.start, round(distance_m), window)
    gain = segment[6]
    return replace(
        source.effort,
        distance_m=distance_m,
        duration_s=duration,
        elevation_gain_m=gain if isinstance(gain, (int, float)) and isfinite(gain) else None,
    )


def evaluate_segment_predictions(
    workouts: pd.DataFrame, evaluation_date: datetime, expected_ascent_m: float
) -> dict[int, RaceEvaluation]:
    """Evaluate segment evidence for each standard target at a completed-workout cutoff."""
    evaluator = _SegmentEvaluator()
    sources = _segment_sources(workouts, evaluator)
    cutoff = _utc_naive(evaluation_date)
    results = {}
    for distance in RACE_TARGET_DISTANCES_M:
        efforts = [
            segment
            for source in sources
            if source.effort.end is not None
            and source.effort.end <= cutoff
            and (segment := _segment_effort(source, distance / 2)) is not None
        ]
        results[distance] = evaluator.evaluate(efforts, distance, cutoff, expected_ascent_m)
    return results


def backtest_segment_efforts(
    workouts: pd.DataFrame, targets: list[BacktestCase] | None = None
) -> list[BacktestCase]:
    """Compare fastest half-actual-distance segments from completed prior workouts."""
    evaluator = _SegmentEvaluator()
    if targets is None:
        targets = evaluator.backtest(race_efforts_from_workouts(workouts))
    sources = _segment_sources(workouts, evaluator)
    cases = []
    for target in targets:
        evidence = [
            segment
            for source in sources
            if source.effort.end is not None
            and source.effort.end < target.target_date
            and (segment := _segment_effort(source, target.actual_distance_m / 2)) is not None
        ]
        result = evaluator._evaluate(
            evidence,
            target.actual_distance_m,
            target.target_date,
            RACE_TARGET_TOLERANCE_FRACTIONS[round(target.target_distance_m)],
            target.target_ascent_m,
        )
        cases.append(
            replace(
                target,
                status=result.status,
                evidence_count=result.evidence_count,
                estimates=result.estimates,
                elevation=result.elevation,
            )
        )
    return cases
