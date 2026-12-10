"""Transparent race-time evidence evaluation and historical backtesting."""

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from math import isfinite

import pandas as pd

from logic.constants import (
    RACE_DEFAULT_EXPECTED_ASCENT_M,
    RACE_EVALUATION_WINDOW_DAYS,
    RACE_HEART_RATE_MAX_VALID_BPM,
    RACE_HEART_RATE_MAX_WINDOW_DAYS,
    RACE_HEART_RATE_TARGET_BANDS,
    RACE_MAX_EXTRAPOLATION_FACTOR,
    RACE_MIN_ELEVATION_CALIBRATION_EFFORTS,
    RACE_MIN_EVIDENCE_EFFORTS,
    RACE_MIN_TARGET_DISTANCE_FRACTION,
    RACE_RECENCY_HALF_LIFE_DAYS,
    RACE_TARGET_TOLERANCE_FRACTIONS,
)
from logic.workout_manager.workout_route import WorkoutRoute

_CALIBRATION_VARIATION_NEEDED = "Calibration needs variation in both distance and ascent."


@dataclass(frozen=True)
class RaceEffort:
    """One running performance with route and environmental context."""

    distance_m: float
    duration_s: float
    start: datetime
    gps_coverage: float = 1.0
    elevation_gain_m: float | None = None
    temperature_c: float | None = None
    humidity_pct: float | None = None
    end: datetime | None = None
    average_hr_bpm: float | None = None
    maximum_hr_bpm: float | None = None


@dataclass(frozen=True)
class RaceEstimate:
    """One candidate method's predicted race duration."""

    predicted_seconds: float
    method: str
    extrapolated: bool = False


@dataclass(frozen=True)
class ElevationEvaluation:
    """Experimental adjustment and its same-evidence unadjusted comparison."""

    status: str
    reason: str
    expected_ascent_m: float | None
    evidence_count: int
    coefficient_s_per_m: float | None = None
    extrapolated: bool = False
    baseline_estimates: dict[str, RaceEstimate] = field(default_factory=dict)
    adjusted_estimates: dict[str, RaceEstimate] = field(default_factory=dict)


@dataclass(frozen=True)
class RaceEvaluation:
    """Evidence status, candidate estimates, and documented limitations."""

    status: str
    evidence_count: int
    estimates: dict[str, RaceEstimate]
    limitations: tuple[str, ...]
    elevation: ElevationEvaluation | None = None
    unavailable_estimates: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class BacktestCase:
    """One later comparable performance evaluated only against prior evidence."""

    target_distance_m: float
    target_date: datetime
    actual_seconds: float
    status: str
    evidence_count: int
    estimates: dict[str, RaceEstimate]
    actual_distance_m: float
    elevation: ElevationEvaluation | None = None
    target_ascent_m: float | None = None
    unavailable_estimates: dict[str, str] = field(default_factory=dict)


class RaceTimeEvaluator:
    """Evaluate documented candidates and backtest without look-ahead."""

    def __init__(self, gps_min_coverage: float = 0.8) -> None:
        self.gps_min_coverage = gps_min_coverage

    @staticmethod
    def _valid_effort(effort: RaceEffort) -> bool:
        return (
            isfinite(effort.distance_m)
            and effort.distance_m > 0
            and isfinite(effort.duration_s)
            and effort.duration_s > 0
            and isfinite(effort.gps_coverage)
            and 0 <= effort.gps_coverage <= 1
        )

    def _recent_efforts(
        self,
        efforts: Iterable[RaceEffort],
        evaluation_date: datetime,
    ) -> list[RaceEffort]:
        cutoff = (
            evaluation_date - timedelta(days=RACE_EVALUATION_WINDOW_DAYS)
            if RACE_EVALUATION_WINDOW_DAYS > 0
            else datetime.min.replace(tzinfo=evaluation_date.tzinfo)
        )
        return [
            effort
            for effort in efforts
            if self._valid_effort(effort)
            and effort.gps_coverage >= self.gps_min_coverage
            and cutoff <= effort.start <= evaluation_date
        ]

    def _recency_weights(
        self,
        efforts: list[RaceEffort],
        evaluation_date: datetime,
    ) -> list[float]:
        return [
            0.5
            ** (
                max((evaluation_date - effort.start).total_seconds(), 0)
                / 86400.0
                / RACE_RECENCY_HALF_LIFE_DAYS
            )
            for effort in efforts
        ]

    @staticmethod
    def _weighted_median(values: list[float], weights: list[float]) -> float:
        if not values:
            return 0.0
        return RaceTimeEvaluator._weighted_quantile(values, weights, 0.5)

    @staticmethod
    def _weighted_quantile(values: list[float], weights: list[float], quantile: float) -> float:
        if not values or not 0 < quantile <= 1:
            raise ValueError("A weighted quantile needs values and a quantile in (0, 1].")
        pairs = sorted(zip(values, weights, strict=True), key=lambda pair: pair[0])
        total_weight = sum(weights)
        if not isfinite(total_weight) or total_weight <= 0:
            raise ValueError("A weighted quantile needs positive finite total weight.")
        threshold = total_weight * quantile
        cumulative = 0.0
        for value, weight in pairs:
            cumulative += weight
            if cumulative >= threshold:
                return value
        return pairs[-1][0]

    def _is_single_comparable_effort(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        tolerance: float,
    ) -> bool:
        if len(efforts) != 1:
            return False
        effort = efforts[0]
        lower = target_distance_m * (1 - tolerance)
        upper = target_distance_m * (1 + tolerance)
        return lower <= effort.distance_m <= upper and effort.gps_coverage >= self.gps_min_coverage

    def evaluate(
        self,
        efforts: Iterable[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        expected_ascent_m: float = RACE_DEFAULT_EXPECTED_ASCENT_M,
    ) -> RaceEvaluation:
        """Return candidate estimates or an explicit insufficient-data result."""
        if not isfinite(expected_ascent_m) or expected_ascent_m < 0:
            raise ValueError("Expected ascent must be a finite non-negative value in metres.")
        tolerance = RACE_TARGET_TOLERANCE_FRACTIONS.get(round(target_distance_m), 0.10)
        return self._evaluate(
            efforts, target_distance_m, evaluation_date, tolerance, expected_ascent_m
        )

    def _evaluate(
        self,
        efforts: Iterable[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        tolerance: float,
        expected_ascent_m: float | None,
    ) -> RaceEvaluation:
        effort_list = list(efforts)
        recent = self._recent_efforts(effort_list, evaluation_date)
        observed_maximum = self._observed_heart_rate_maximum(effort_list, evaluation_date)
        limitations = self._limitations(recent)
        if target_distance_m <= 0:
            return RaceEvaluation("insufficient", len(recent), {}, limitations)
        reason = self._insufficient_reason(recent, target_distance_m, tolerance)
        if reason is not None:
            return RaceEvaluation("insufficient", len(recent), {}, limitations + (reason,))

        estimates = self._candidate_estimates(
            recent, target_distance_m, evaluation_date, observed_maximum
        )
        if not estimates:
            return RaceEvaluation(
                "insufficient",
                len(recent),
                {},
                limitations + ("candidate method could not fit evidence",),
            )
        elevation = self._evaluate_elevation(
            recent,
            target_distance_m,
            evaluation_date,
            tolerance,
            expected_ascent_m,
            observed_maximum,
        )
        return RaceEvaluation(
            "sufficient",
            len(recent),
            estimates,
            limitations,
            elevation,
            self._unavailable_candidate_reasons(
                recent, target_distance_m, evaluation_date, observed_maximum
            ),
        )

    def _insufficient_reason(
        self, recent: list[RaceEffort], target_distance_m: float, tolerance: float
    ) -> str | None:
        if not recent:
            return "no qualifying efforts"
        if len(recent) == 1 and not self._is_single_comparable_effort(
            recent, target_distance_m, tolerance
        ):
            return "one effort is not within the comparable target band"
        if 1 < len(recent) < RACE_MIN_EVIDENCE_EFFORTS:
            return "fewer than 3 qualifying efforts"
        longest_evidence_m = max(effort.distance_m for effort in recent)
        if longest_evidence_m < target_distance_m * RACE_MIN_TARGET_DISTANCE_FRACTION:
            return "insufficient distance evidence"
        if target_distance_m / longest_evidence_m > RACE_MAX_EXTRAPOLATION_FACTOR:
            return "extrapolation limit exceeded"
        return None

    def _candidate_estimates(
        self,
        recent: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        observed_maximum: float | None = None,
    ) -> dict[str, RaceEstimate]:
        weights = self._recency_weights(recent, evaluation_date)
        estimates = {
            "recent_pace_baseline": RaceEstimate(
                self._recent_pace_baseline(recent, target_distance_m, weights),
                "recent_pace_baseline",
            ),
            "linear_pace": RaceEstimate(
                self._linear_pace(recent, target_distance_m, weights),
                "linear_pace",
            ),
            "riegel": RaceEstimate(
                self._riegel(recent, target_distance_m, weights),
                "riegel",
            ),
            "vdot": RaceEstimate(
                self._vdot(recent, target_distance_m, weights),
                "vdot",
            ),
        }
        heart_rate_estimate, _ = self._heart_rate_estimate(
            recent, target_distance_m, evaluation_date, observed_maximum
        )
        if heart_rate_estimate is not None:
            estimates["heart_rate"] = heart_rate_estimate
        return {
            name: estimate for name, estimate in estimates.items() if estimate.predicted_seconds > 0
        }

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
        return {"heart_rate": reason} if reason is not None else {}

    @staticmethod
    def _valid_heart_rate(value: float | None) -> bool:
        return value is not None and isfinite(value) and 0 < value <= RACE_HEART_RATE_MAX_VALID_BPM

    def _observed_heart_rate_maximum(
        self, efforts: list[RaceEffort], evaluation_date: datetime
    ) -> float | None:
        window_start = evaluation_date - timedelta(days=RACE_HEART_RATE_MAX_WINDOW_DAYS)
        maxima: list[float] = []
        for effort in efforts:
            maximum = effort.maximum_hr_bpm
            if (
                effort.end is not None
                and effort.start <= effort.end <= evaluation_date
                and window_start <= effort.end
                and maximum is not None
                and self._valid_heart_rate(maximum)
            ):
                maxima.append(maximum)
        return max(maxima) if maxima else None

    def _heart_rate_estimate(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        observed_maximum: float | None,
    ) -> tuple[RaceEstimate | None, str | None]:
        band_targets = [
            distance
            for distance in RACE_HEART_RATE_TARGET_BANDS
            if abs(target_distance_m - distance)
            <= distance * RACE_TARGET_TOLERANCE_FRACTIONS[distance]
        ]
        if not band_targets:
            return None, "No heart-rate target band is configured for this distance."
        band_distance = min(band_targets, key=lambda distance: abs(target_distance_m - distance))
        band = RACE_HEART_RATE_TARGET_BANDS[band_distance]
        if observed_maximum is None:
            return None, (
                "No valid maximum heart rate was observed in a completed workout "
                f"during the preceding {RACE_HEART_RATE_MAX_WINDOW_DAYS} days."
            )
        calibration = [
            effort
            for effort in efforts
            if effort.end is not None
            and effort.start <= effort.end <= evaluation_date
            and self._valid_heart_rate(effort.average_hr_bpm)
        ]
        if len(calibration) < RACE_MIN_EVIDENCE_EFFORTS:
            return None, "At least 3 completed efforts with valid average heart rate are required."
        tolerance = RACE_TARGET_TOLERANCE_FRACTIONS[band_distance]
        reason = self._insufficient_reason(calibration, target_distance_m, tolerance)
        if reason is not None:
            return None, f"Heart-rate calibration evidence is insufficient: {reason}."

        target_hr = observed_maximum * sum(band) / 2
        return self._fit_heart_rate_speed(
            calibration, target_distance_m, target_hr, evaluation_date
        )

    def _fit_heart_rate_speed(
        self,
        calibration: list[RaceEffort],
        target_distance_m: float,
        target_hr: float,
        evaluation_date: datetime,
    ) -> tuple[RaceEstimate | None, str | None]:
        heart_rates = [
            effort.average_hr_bpm for effort in calibration if effort.average_hr_bpm is not None
        ]
        if len(set(heart_rates)) < 2:
            return None, "Average heart rate does not vary enough to fit a speed relationship."
        weights = self._recency_weights(calibration, evaluation_date)
        weight_sum = sum(weights)
        mean_hr = sum(hr * weight for hr, weight in zip(heart_rates, weights, strict=True))
        mean_hr /= weight_sum
        speeds = [effort.distance_m / effort.duration_s for effort in calibration]
        mean_speed = sum(speed * weight for speed, weight in zip(speeds, weights, strict=True))
        mean_speed /= weight_sum
        variance = sum(
            weight * (hr - mean_hr) ** 2 for hr, weight in zip(heart_rates, weights, strict=True)
        )
        if variance <= 0 or not isfinite(variance):
            return None, "Average heart rate does not vary enough to fit a speed relationship."
        covariance = sum(
            weight * (hr - mean_hr) * (speed - mean_speed)
            for hr, speed, weight in zip(heart_rates, speeds, weights, strict=True)
        )
        slope = covariance / variance
        if not isfinite(slope) or slope <= 0:
            return None, "Average heart rate and speed do not have a positive relationship."
        predicted_speed = mean_speed + slope * (target_hr - mean_hr)
        if not isfinite(predicted_speed) or predicted_speed <= 0:
            return None, "The heart-rate-to-speed fit produced a non-positive prediction."
        observed_minimum = min(heart_rates)
        observed_average_maximum = max(heart_rates)
        extrapolated = not observed_minimum <= target_hr <= observed_average_maximum
        return (
            RaceEstimate(target_distance_m / predicted_speed, "heart_rate", extrapolated),
            None,
        )

    def _fit_elevation_coefficient(
        self, efforts: list[RaceEffort], evaluation_date: datetime
    ) -> tuple[float | None, str]:
        weights = self._recency_weights(efforts, evaluation_date)
        weight_sum = sum(weights)
        if weight_sum <= 0:
            return None, "Calibration weights are too small."
        distances = [effort.distance_m / 1000 for effort in efforts]
        ascents = [
            effort.elevation_gain_m / distance
            for effort, distance in zip(efforts, distances, strict=True)
            if effort.elevation_gain_m is not None
        ]
        if min(ascents) == max(ascents):
            return None, _CALIBRATION_VARIATION_NEEDED
        paces = [effort.duration_s / distance for effort, distance in zip(efforts, distances)]
        distance_mean = sum(w * x for w, x in zip(weights, distances, strict=True)) / weight_sum
        ascent_mean = sum(w * x for w, x in zip(weights, ascents, strict=True)) / weight_sum
        pace_mean = sum(w * x for w, x in zip(weights, paces, strict=True)) / weight_sum
        centered = [
            (w, x - distance_mean, z - ascent_mean, y - pace_mean)
            for w, x, z, y in zip(weights, distances, ascents, paces, strict=True)
        ]
        sxx = sum(w * x * x for w, x, _, _ in centered)
        szz = sum(w * z * z for w, _, z, _ in centered)
        sxz = sum(w * x * z for w, x, z, _ in centered)
        sxy = sum(w * x * y for w, x, _, y in centered)
        szy = sum(w * z * y for w, _, z, y in centered)
        if szz <= 0:
            return None, _CALIBRATION_VARIATION_NEEDED
        if min(distances) == max(distances):
            coefficient = szy / szz
        else:
            if sxx <= 0:
                return None, _CALIBRATION_VARIATION_NEEDED
            residual_variance = szz - sxz * sxz / sxx
            if residual_variance <= szz * 1e-12:
                return None, "Distance and ascent do not vary independently enough for calibration."
            coefficient = (szy - sxz * sxy / sxx) / residual_variance
        if not isfinite(coefficient) or coefficient <= 0:
            return None, "The fitted elevation effect is non-positive or invalid."
        return coefficient, ""

    def _evaluate_elevation(
        self,
        recent: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        tolerance: float,
        expected_ascent_m: float | None,
        observed_maximum: float | None,
    ) -> ElevationEvaluation:
        known = [
            effort
            for effort in recent
            if effort.end is not None
            and effort.start <= effort.end <= evaluation_date
            and effort.elevation_gain_m is not None
            and isfinite(effort.elevation_gain_m)
            and effort.elevation_gain_m >= 0
        ]

        def unavailable(reason: str) -> ElevationEvaluation:
            return ElevationEvaluation("unavailable", reason, expected_ascent_m, len(known))

        if expected_ascent_m is None or not isfinite(expected_ascent_m) or expected_ascent_m < 0:
            return unavailable("Target ascent is unavailable.")
        if len(known) < RACE_MIN_ELEVATION_CALIBRATION_EFFORTS:
            return unavailable(
                f"At least {RACE_MIN_ELEVATION_CALIBRATION_EFFORTS} completed workouts "
                "with known ascent are required."
            )
        reason = self._insufficient_reason(known, target_distance_m, tolerance)
        if reason is not None:
            return unavailable(reason)
        coefficient, reason = self._fit_elevation_coefficient(known, evaluation_date)
        if coefficient is None:
            return unavailable(reason)
        return self._build_elevation_evaluation(
            known,
            target_distance_m,
            evaluation_date,
            expected_ascent_m,
            coefficient,
            observed_maximum,
        )

    def _build_elevation_evaluation(
        self,
        known: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        expected_ascent_m: float,
        coefficient: float,
        observed_maximum: float | None,
    ) -> ElevationEvaluation:
        flat = self._flat_elevation_efforts(known, coefficient)
        if flat is None:
            reason = "Calibrated flat duration is non-positive."
            return ElevationEvaluation(
                "unavailable", reason, expected_ascent_m, len(known), coefficient
            )
        baseline, adjusted = self._paired_elevation_estimates(
            known,
            flat,
            target_distance_m,
            evaluation_date,
            expected_ascent_m,
            coefficient,
            observed_maximum,
        )
        if not adjusted:
            reason = "No comparable candidate estimates."
            return ElevationEvaluation(
                "unavailable", reason, expected_ascent_m, len(known), coefficient
            )
        grades = [
            effort.elevation_gain_m / effort.distance_m
            for effort in known
            if effort.elevation_gain_m is not None
        ]
        target_grade = expected_ascent_m / target_distance_m
        return ElevationEvaluation(
            "available",
            "",
            expected_ascent_m,
            len(known),
            coefficient,
            target_grade < min(grades) or target_grade > max(grades),
            baseline,
            adjusted,
        )

    @staticmethod
    def _flat_elevation_efforts(
        efforts: list[RaceEffort], coefficient: float
    ) -> list[RaceEffort] | None:
        flat = [
            replace(effort, duration_s=effort.duration_s - coefficient * effort.elevation_gain_m)
            for effort in efforts
            if effort.elevation_gain_m is not None
        ]
        return None if any(effort.duration_s <= 0 for effort in flat) else flat

    def _paired_elevation_estimates(
        self,
        known: list[RaceEffort],
        flat: list[RaceEffort],
        target_distance_m: float,
        evaluation_date: datetime,
        expected_ascent_m: float,
        coefficient: float,
        observed_maximum: float | None,
    ) -> tuple[dict[str, RaceEstimate], dict[str, RaceEstimate]]:
        baseline = self._candidate_estimates(
            known, target_distance_m, evaluation_date, observed_maximum
        )
        adjusted = self._candidate_estimates(
            flat, target_distance_m, evaluation_date, observed_maximum
        )
        adjusted = {
            name: RaceEstimate(
                estimate.predicted_seconds + coefficient * expected_ascent_m,
                name,
                estimate.extrapolated,
            )
            for name, estimate in adjusted.items()
            if name in baseline
        }
        baseline = {name: estimate for name, estimate in baseline.items() if name in adjusted}
        return baseline, adjusted

    @staticmethod
    def _limitations(efforts: list[RaceEffort]) -> tuple[str, ...]:
        limitations: list[str] = [
            "Weather is not corrected; elevation adjustment is experimental.",
            "GPS interruptions are excluded below 80% route time coverage.",
            "All prior efforts are retained; recent evidence is weighted with a 180-day half-life.",
        ]
        if any(
            effort.elevation_gain_m is not None
            or effort.temperature_c is not None
            or effort.humidity_pct is not None
            for effort in efforts
        ):
            limitations.append(
                "Weather metadata is context only; elevation estimates may be noisy."
            )
        return tuple(limitations)

    @staticmethod
    def _median(values: list[float]) -> float:
        ordered = sorted(values)
        middle = len(ordered) // 2
        if len(ordered) % 2:
            return ordered[middle]
        return (ordered[middle - 1] + ordered[middle]) / 2

    def _recent_pace_baseline(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        weights: list[float],
    ) -> float:
        paces = [effort.duration_s * 1000.0 / effort.distance_m for effort in efforts]
        return self._weighted_median(paces, weights) * target_distance_m / 1000.0

    def _linear_pace(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        weights: list[float],
    ) -> float:
        distances = [effort.distance_m for effort in efforts]
        durations = [effort.duration_s for effort in efforts]
        if min(distances) == max(distances):
            return 0.0
        weight_sum = sum(weights)
        distance_mean = (
            sum(distance * weight for distance, weight in zip(distances, weights, strict=True))
            / weight_sum
        )
        duration_mean = (
            sum(duration * weight for duration, weight in zip(durations, weights, strict=True))
            / weight_sum
        )
        denominator = sum(
            weight * (distance - distance_mean) ** 2
            for distance, weight in zip(distances, weights, strict=True)
        )
        if denominator == 0:
            return 0.0
        slope = (
            sum(
                weight * (distance - distance_mean) * (duration - duration_mean)
                for distance, duration, weight in zip(
                    distances,
                    durations,
                    weights,
                    strict=True,
                )
            )
            / denominator
        )
        intercept = duration_mean - slope * distance_mean
        predicted = intercept + slope * target_distance_m
        return predicted if predicted > 0 else 0.0

    @staticmethod
    def _riegel_projections(efforts: list[RaceEffort], target_distance_m: float) -> list[float]:
        return [
            effort.duration_s * (target_distance_m / effort.distance_m) ** 1.06
            for effort in efforts
        ]

    def _riegel(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        weights: list[float],
    ) -> float:
        return self._weighted_median(self._riegel_projections(efforts, target_distance_m), weights)

    @staticmethod
    def _vdot_effort(effort: RaceEffort) -> float:
        velocity_m_per_min = effort.distance_m / (effort.duration_s / 60.0)
        oxygen_cost = -4.60 + 0.182258 * velocity_m_per_min
        oxygen_cost += 0.000104 * velocity_m_per_min**2
        duration_min = effort.duration_s / 60.0
        fraction = (
            0.8
            + 0.1894393 * 2.718281828459045 ** (-0.012778 * duration_min)
            + 0.2989558 * 2.718281828459045 ** (-0.1932605 * duration_min)
        )
        if fraction <= 0:
            return 0.0
        vdot = oxygen_cost / fraction
        return vdot if vdot > 0 else 0.0

    @staticmethod
    def _vdot_target_duration(vdot: float, target_distance_m: float) -> float:
        lower_s = 60.0
        upper_s = 86400.0
        for _ in range(60):
            middle_s = (lower_s + upper_s) / 2
            velocity_m_per_min = target_distance_m / (middle_s / 60.0)
            direct_oxygen = -4.60 + 0.182258 * velocity_m_per_min
            direct_oxygen += 0.000104 * velocity_m_per_min**2
            duration_min = middle_s / 60.0
            fraction = (
                0.8
                + 0.1894393 * 2.718281828459045 ** (-0.012778 * duration_min)
                + 0.2989558 * 2.718281828459045 ** (-0.1932605 * duration_min)
            )
            predicted_vdot = direct_oxygen / fraction if fraction > 0 else 0.0
            if predicted_vdot > vdot:
                lower_s = middle_s
            else:
                upper_s = middle_s
        return (lower_s + upper_s) / 2

    def _vdot(
        self,
        efforts: list[RaceEffort],
        target_distance_m: float,
        weights: list[float],
    ) -> float:
        vdots = [vdot for effort in efforts if (vdot := self._vdot_effort(effort)) > 0]
        if not vdots:
            return 0.0
        weighted_weights = [
            weight
            for effort, weight in zip(efforts, weights, strict=True)
            if self._vdot_effort(effort) > 0
        ]
        return self._vdot_target_duration(
            self._weighted_median(vdots, weighted_weights),
            target_distance_m,
        )

    def backtest(
        self,
        efforts: Iterable[RaceEffort],
        target_distances_m: tuple[int, ...] = (5000, 10000, 21097, 42195),
        tolerance_fractions: dict[int, float] | None = None,
    ) -> list[BacktestCase]:
        """Predict each target's actual distance using only completed prior efforts."""
        if tolerance_fractions is None:
            tolerance_fractions = {
                5000: 0.20,
                10000: 0.20,
                21097: 0.10,
                42195: 0.10,
            }
        effort_list = list(efforts)
        cases: list[BacktestCase] = []
        for target_m in target_distances_m:
            tolerance = tolerance_fractions.get(target_m, 0.05)
            cases.extend(self._backtest_distance(effort_list, target_m, tolerance))
        return cases

    def _backtest_distance(
        self, efforts: list[RaceEffort], target_m: int, tolerance: float
    ) -> list[BacktestCase]:
        lower = target_m * (1 - tolerance)
        upper = target_m * (1 + tolerance)
        targets = [
            effort
            for effort in efforts
            if lower <= effort.distance_m <= upper
            and self._valid_effort(effort)
            and effort.end is not None
            and effort.start <= effort.end
            and effort.gps_coverage >= self.gps_min_coverage
        ]
        cases = []
        for target in sorted(targets, key=lambda effort: effort.start):
            report = self._evaluate(
                (
                    effort
                    for effort in efforts
                    if effort.start < target.start
                    and effort.end is not None
                    and effort.start <= effort.end < target.start
                ),
                target.distance_m,
                target.start,
                tolerance,
                target.elevation_gain_m,
            )
            cases.append(
                BacktestCase(
                    target_distance_m=target_m,
                    target_date=target.start,
                    actual_seconds=target.duration_s,
                    status=report.status,
                    evidence_count=report.evidence_count,
                    estimates=report.estimates,
                    actual_distance_m=target.distance_m,
                    elevation=report.elevation,
                    target_ascent_m=target.elevation_gain_m,
                    unavailable_estimates=report.unavailable_estimates,
                )
            )
        return cases


def _workout_datetime(value: object) -> datetime | None:
    if not isinstance(value, (str, datetime)):
        return None
    parsed = pd.to_datetime(value, utc=True, errors="coerce")
    if pd.isna(parsed):
        return None
    return parsed.tz_localize(None).to_pydatetime()


def _route_traces(row: object) -> list[WorkoutRoute]:
    route_parts = getattr(row, "route_parts", None)
    if isinstance(route_parts, list):
        traces = [part for part in route_parts if isinstance(part, WorkoutRoute)]
        if traces:
            return traces
    route = getattr(row, "route", None)
    return [route] if isinstance(route, WorkoutRoute) else []


def _optional_number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) else None


def _race_effort_from_workout(row: object) -> RaceEffort | None:
    distance_m = _optional_number(getattr(row, "distance", None))
    duration_s = _optional_number(getattr(row, "duration", None))
    start_value = getattr(row, "startDateUtc", getattr(row, "startDate", None))
    end_value = getattr(row, "endDateUtc", getattr(row, "endDate", None))
    start = _workout_datetime(start_value)
    if distance_m is None or duration_s is None or distance_m <= 0 or duration_s <= 0:
        return None
    if start is None:
        return None

    traces = _route_traces(row)
    gps_coverage = WorkoutRoute.calculate_time_coverage(traces, duration_s)
    elevation_gain = _optional_number(getattr(row, "ElevationAscended", None))
    if elevation_gain is not None and (not isfinite(elevation_gain) or elevation_gain < 0):
        elevation_gain = None
    if elevation_gain is None and traces:
        route_gains = [trace.estimated_elevation_gain_m() for trace in traces]
        if all(gain is not None for gain in route_gains):
            elevation_gain = sum(gain for gain in route_gains if gain is not None)

    return RaceEffort(
        distance_m=distance_m,
        duration_s=duration_s,
        start=start,
        gps_coverage=gps_coverage if gps_coverage is not None else 0.0,
        elevation_gain_m=elevation_gain,
        temperature_c=_optional_number(getattr(row, "WeatherTemperature", None)),
        humidity_pct=_optional_number(getattr(row, "WeatherHumidity", None)),
        end=_workout_datetime(end_value),
        average_hr_bpm=_optional_number(getattr(row, "averageHeartRate", None)),
        maximum_hr_bpm=_optional_number(getattr(row, "maximumHeartRate", None)),
    )


def race_efforts_from_workouts(workouts: pd.DataFrame) -> list[RaceEffort]:
    """Convert running workout rows with usable GPS traces into race efforts."""
    required = {"activityType", "startDate", "distance", "duration"}
    if not required.issubset(workouts.columns):
        return []

    running = workouts[
        workouts["activityType"]
        .fillna("")
        .astype(str)
        .str.contains(
            r"\brunning\b",
            case=False,
            regex=True,
        )
    ]
    return [
        effort
        for row in running.itertuples(index=False)
        if (effort := _race_effort_from_workout(row)) is not None
    ]
