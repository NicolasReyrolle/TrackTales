"""Separate GPS-segment evidence for historical race-time comparisons."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime
from math import isfinite
from typing import cast

import pandas as pd

from logic.constants import (
    RACE_CRITICAL_SPEED_SEGMENT_DISTANCES_M,
    RACE_FAST_SEGMENT_QUANTILE,
    RACE_MAX_EXTRAPOLATION_FACTOR,
    RACE_MIN_EVIDENCE_EFFORTS,
    RACE_MIN_TARGET_DISTANCE_FRACTION,
    RACE_TARGET_DISTANCES_M,
    RACE_TARGET_TOLERANCE_FRACTIONS,
)
from logic.race_time_evaluator import (
    BacktestCase,
    ElevationEvaluation,
    RaceEffort,
    RaceEstimate,
    RaceEvaluation,
    RaceTimeEvaluator,
    _race_effort_from_workout,
    race_efforts_from_workouts,
)
from logic.workout_manager.route_heart_rate import (
    HeartRateSampleIndex,
    annotate_route_with_heart_rate,
)
from logic.workout_manager.segment_search import build_segment_row, find_fastest_segment_indices
from logic.workout_manager.segments import WorkoutManagerSegmentsMixin
from logic.workout_manager.workout_route import WorkoutRoute


class _SegmentEvaluator(RaceTimeEvaluator):
    def __init__(self, heart_rate_maximum_efforts: list[RaceEffort] | None = None) -> None:
        super().__init__()
        self._heart_rate_maximum_efforts = heart_rate_maximum_efforts

    def _observed_heart_rate_maximum(
        self, efforts: list[RaceEffort], evaluation_date: datetime
    ) -> float | None:
        maximum_efforts = self._heart_rate_maximum_efforts
        return super()._observed_heart_rate_maximum(
            efforts if maximum_efforts is None else maximum_efforts,
            evaluation_date,
        )

    def _candidate_estimates(
        self,
        recent: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        observed_maximum: float | None = None,
    ) -> dict[str, RaceEstimate]:
        estimates = super()._candidate_estimates(
            recent, target_distance_m, evaluation_date, observed_maximum
        )
        predicted = self._weighted_quantile(
            self._riegel_projections(recent, target_distance_m),
            self._recency_weights(recent, evaluation_date),
            RACE_FAST_SEGMENT_QUANTILE,
        )
        heart_rate = estimates.pop("heart_rate", None)
        if heart_rate is not None:
            estimates["segment_heart_rate"] = RaceEstimate(
                heart_rate.predicted_seconds,
                "segment_heart_rate",
                heart_rate.extrapolated,
            )
        if predicted > 0:
            estimates["riegel_p10"] = RaceEstimate(
                predicted,
                "riegel_p10",
                target_distance_m > max(effort.distance_m for effort in recent),
            )
        return estimates

    def _unavailable_candidate_reasons(
        self,
        recent: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        observed_maximum: float | None = None,
    ) -> dict[str, str]:
        _, reason = self._heart_rate_estimate(
            recent, target_distance_m, evaluation_date, observed_maximum
        )
        return {"segment_heart_rate": reason} if reason is not None else {}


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


def _segment_sources(
    workouts: pd.DataFrame,
    evaluator: RaceTimeEvaluator,
    heart_rate_samples: pd.DataFrame | None = None,
) -> list[_SegmentSource]:
    required = {"activityType", "startDate", "distance", "duration"}
    if not required.issubset(workouts.columns):
        return []
    running = workouts[
        workouts["activityType"].fillna("").astype(str).str.contains(r"\brunning\b", case=False)
    ]
    heart_rate_index = (
        HeartRateSampleIndex(heart_rate_samples) if heart_rate_samples is not None else None
    )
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
        if heart_rate_index is not None:
            samples = heart_rate_index.for_workout(effort.start, effort.end)
            traces = [annotate_route_with_heart_rate(trace, samples) for trace in traces]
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
    segment_heart_rates = []
    for point in trace.points[start_idx : end_idx + 1]:
        if (heart_rate := point.heart_rate) is not None and RaceTimeEvaluator._valid_heart_rate(
            heart_rate
        ):
            segment_heart_rates.append(heart_rate)
    segment = build_segment_row(source.effort.start, round(distance_m), window)
    gain = segment[6]
    segment_effort = cast(
        RaceEffort,
        replace(
            source.effort,
            distance_m=distance_m,
            duration_s=duration,
            elevation_gain_m=gain if isinstance(gain, (int, float)) and isfinite(gain) else None,
            average_hr_bpm=(
                sum(segment_heart_rates) / len(segment_heart_rates) if segment_heart_rates else None
            ),
        ),
    )
    return segment_effort


def _critical_speed_points(sources: list[_SegmentSource]) -> list[RaceEffort]:
    return [
        segment
        for source in sources
        for distance in RACE_CRITICAL_SPEED_SEGMENT_DISTANCES_M
        if (segment := _segment_effort(source, distance)) is not None
    ]


def _critical_speed_estimate(
    efforts: list[RaceEffort], target_distance_m: float, evaluation_date: datetime
) -> tuple[RaceEstimate | None, str | None]:
    evaluator = RaceTimeEvaluator()
    recent = [
        effort
        for effort in evaluator._recent_efforts(efforts, evaluation_date)
        if effort.end is not None and effort.start <= effort.end <= evaluation_date
    ]
    workout_keys = {(effort.start, effort.end) for effort in recent}
    if len(workout_keys) < RACE_MIN_EVIDENCE_EFFORTS:
        return None, "At least 3 distinct completed workouts with GPS segments are required."
    if len({effort.distance_m for effort in recent}) < RACE_MIN_EVIDENCE_EFFORTS:
        return None, "At least 3 distinct segment distances are required for the fit."
    longest_distance_m = max(effort.distance_m for effort in recent)
    if longest_distance_m < target_distance_m * RACE_MIN_TARGET_DISTANCE_FRACTION:
        return None, "Critical Speed evidence does not reach half the target distance."
    if target_distance_m / longest_distance_m > RACE_MAX_EXTRAPOLATION_FACTOR:
        return None, "Critical Speed extrapolation limit exceeded."

    critical_speed, d_prime, reason = _critical_speed_parameters(recent, evaluation_date)
    if reason is not None or critical_speed is None or d_prime is None:
        return None, reason or "Critical Speed fit failed."
    if target_distance_m <= d_prime:
        return None, "Critical Speed D-prime is not below the target distance."
    predicted_seconds = (target_distance_m - d_prime) / critical_speed
    if not isfinite(predicted_seconds) or predicted_seconds <= 0:
        return None, "Critical Speed fit produced a non-positive prediction."
    return (
        RaceEstimate(
            predicted_seconds,
            "critical_speed",
            target_distance_m > longest_distance_m,
        ),
        None,
    )


def _critical_speed_parameters(
    efforts: list[RaceEffort], evaluation_date: datetime
) -> tuple[float | None, float | None, str | None]:
    evaluator = RaceTimeEvaluator()
    weights = evaluator._recency_weights(efforts, evaluation_date)
    workout_counts: dict[tuple[datetime, datetime | None], int] = {}
    for effort in efforts:
        key = (effort.start, effort.end)
        workout_counts[key] = workout_counts.get(key, 0) + 1
    weights = [
        weight / workout_counts[(effort.start, effort.end)]
        for effort, weight in zip(efforts, weights, strict=True)
    ]
    weight_sum = sum(weights)
    if not isfinite(weight_sum) or weight_sum <= 0:
        return None, None, "Critical Speed fit has no positive finite recency weight."

    durations = [effort.duration_s for effort in efforts]
    distances = [effort.distance_m for effort in efforts]
    mean_duration = (
        sum(weight * duration for weight, duration in zip(weights, durations, strict=True))
        / weight_sum
    )
    mean_distance = (
        sum(weight * distance for weight, distance in zip(weights, distances, strict=True))
        / weight_sum
    )
    variance = sum(
        weight * (duration - mean_duration) ** 2
        for weight, duration in zip(weights, durations, strict=True)
    )
    if variance <= 0 or not isfinite(variance):
        return None, None, "Critical Speed segment durations do not vary enough to fit."
    covariance = sum(
        weight * (duration - mean_duration) * (distance - mean_distance)
        for weight, duration, distance in zip(weights, durations, distances, strict=True)
    )
    critical_speed = covariance / variance
    d_prime = mean_distance - critical_speed * mean_duration
    if not isfinite(critical_speed) or critical_speed <= 0 or not isfinite(d_prime) or d_prime < 0:
        return None, None, "Critical Speed fit produced invalid CS or D-prime values."
    return critical_speed, d_prime, None


def _critical_speed_elevation(
    efforts: list[RaceEffort],
    target_distance_m: float,
    evaluation_date: datetime,
    elevation: ElevationEvaluation,
) -> ElevationEvaluation:
    if elevation.status != "available" or elevation.coefficient_s_per_m is None:
        return elevation
    known = [effort for effort in efforts if effort.elevation_gain_m is not None]
    baseline, _ = _critical_speed_estimate(known, target_distance_m, evaluation_date)
    if baseline is None or elevation.expected_ascent_m is None:
        return elevation
    flat = [
        replace(
            effort,
            duration_s=effort.duration_s - elevation.coefficient_s_per_m * effort.elevation_gain_m,
        )
        for effort in known
        if effort.elevation_gain_m is not None
    ]
    if not all(effort.duration_s > 0 for effort in flat):
        return elevation
    adjusted, _ = _critical_speed_estimate(flat, target_distance_m, evaluation_date)
    if adjusted is None:
        return elevation
    baseline_estimates = dict(elevation.baseline_estimates)
    baseline_estimates["critical_speed"] = baseline
    adjusted_estimates = dict(elevation.adjusted_estimates)
    adjusted_estimates["critical_speed"] = RaceEstimate(
        adjusted.predicted_seconds + elevation.coefficient_s_per_m * elevation.expected_ascent_m,
        "critical_speed",
        adjusted.extrapolated,
    )
    updated_elevation = cast(
        ElevationEvaluation,
        replace(
            elevation,
            baseline_estimates=baseline_estimates,
            adjusted_estimates=adjusted_estimates,
        ),
    )
    return updated_elevation


def _merge_critical_speed(
    result: RaceEvaluation,
    efforts: list[RaceEffort],
    target_distance_m: float,
    evaluation_date: datetime,
) -> RaceEvaluation:
    estimate, reason = _critical_speed_estimate(efforts, target_distance_m, evaluation_date)
    estimates = dict(result.estimates)
    unavailable = dict(result.unavailable_estimates)
    if estimate is None:
        unavailable["critical_speed"] = reason or "Critical Speed fit is unavailable."
    else:
        estimates["critical_speed"] = estimate

    if result.elevation is not None:
        result = replace(
            result,
            elevation=_critical_speed_elevation(
                efforts, target_distance_m, evaluation_date, result.elevation
            ),
        )

    if estimate is not None and result.status == "insufficient":
        unique_workouts = {
            (effort.start, effort.end)
            for effort in efforts
            if effort.end is not None and effort.start <= effort.end <= evaluation_date
        }
        result = replace(
            result,
            status="sufficient",
            evidence_count=len(unique_workouts),
            limitations=result.limitations[:-1],
        )
    merged_result = cast(
        RaceEvaluation,
        replace(result, estimates=estimates, unavailable_estimates=unavailable),
    )
    return merged_result


def evaluate_segment_predictions(
    workouts: pd.DataFrame,
    evaluation_date: datetime,
    expected_ascent_m: float,
    heart_rate_samples: pd.DataFrame | None = None,
) -> dict[int, RaceEvaluation]:
    """Evaluate segment evidence for each standard target at a completed-workout cutoff."""
    all_efforts = race_efforts_from_workouts(workouts)
    evaluator = _SegmentEvaluator(all_efforts)
    sources = _segment_sources(workouts, evaluator, heart_rate_samples)
    cutoff = _utc_naive(evaluation_date)
    critical_speed_points = _critical_speed_points(sources)
    results = {}
    for distance in RACE_TARGET_DISTANCES_M:
        efforts = [
            segment
            for source in sources
            if source.effort.end is not None
            and source.effort.end <= cutoff
            and (segment := _segment_effort(source, distance / 2)) is not None
        ]
        result = evaluator.evaluate(efforts, distance, cutoff, expected_ascent_m)
        critical_speed_evidence = [
            effort
            for effort in critical_speed_points
            if effort.end is not None and effort.end <= cutoff
        ]
        results[distance] = _merge_critical_speed(result, critical_speed_evidence, distance, cutoff)
    return results


def backtest_segment_efforts(
    workouts: pd.DataFrame,
    targets: list[BacktestCase] | None = None,
    heart_rate_samples: pd.DataFrame | None = None,
) -> list[BacktestCase]:
    """Compare fastest half-actual-distance segments from completed prior workouts."""
    all_efforts = race_efforts_from_workouts(workouts)
    evaluator = _SegmentEvaluator(all_efforts)
    if targets is None:
        targets = evaluator.backtest(all_efforts)
    sources = _segment_sources(workouts, evaluator, heart_rate_samples)
    critical_speed_points = _critical_speed_points(sources)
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
        critical_speed_evidence = [
            effort
            for effort in critical_speed_points
            if effort.end is not None and effort.end < target.target_date
        ]
        result = _merge_critical_speed(
            result,
            critical_speed_evidence,
            target.actual_distance_m,
            target.target_date,
        )
        cases.append(
            replace(
                target,
                status=result.status,
                evidence_count=result.evidence_count,
                estimates=result.estimates,
                elevation=result.elevation,
                unavailable_estimates=result.unavailable_estimates,
            )
        )
    return cases
