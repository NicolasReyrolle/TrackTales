"""Backtest and explore race-time estimates on a local Apple Health export."""

import argparse
import csv
import sys
from collections.abc import Iterator
from math import isfinite
from pathlib import Path

import pandas as pd

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from logic.constants import (  # noqa: E402
    RACE_DEFAULT_EXPECTED_ASCENT_M,
    RACE_TARGET_DISTANCES_M,
)
from logic.export_parser import ExportParser  # noqa: E402
from logic.race_time_evaluator import (  # noqa: E402
    BacktestCase,
    RaceEffort,
    RaceEstimate,
    RaceEvaluation,
    RaceTimeEvaluator,
    race_efforts_from_workouts,
)
from logic.race_time_segments import (  # noqa: E402
    backtest_segment_efforts,
    evaluate_segment_predictions,
)


def _ascent_argument(value: str) -> float:
    try:
        ascent = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Expected ascent must be a number in metres.") from exc
    if not isfinite(ascent) or ascent < 0:
        raise argparse.ArgumentTypeError("Expected ascent must be finite and non-negative.")
    return ascent


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate race-time methods locally.")
    parser.add_argument("export_zip", type=Path, help="Apple Health export ZIP")
    parser.add_argument(
        "--output",
        type=Path,
        help="Optional CSV report path; without it the summary is printed only",
    )
    parser.add_argument(
        "--predict", action="store_true", help="Print estimates at the last workout instead"
    )
    parser.add_argument(
        "--expected-ascent-m",
        type=_ascent_argument,
        default=RACE_DEFAULT_EXPECTED_ASCENT_M,
        help="Expected total ascent in metres for each prediction (default: 0)",
    )
    args = parser.parse_args()
    if not args.predict and args.expected_ascent_m != RACE_DEFAULT_EXPECTED_ASCENT_M:
        parser.error("--expected-ascent-m requires --predict")
    return args


def _estimate_rows(
    base: dict[str, object],
    comparison: str,
    estimates: dict[str, RaceEstimate],
    actual_seconds: float,
) -> Iterator[dict[str, object]]:
    for estimate in estimates.values():
        error = estimate.predicted_seconds - actual_seconds
        yield {
            **base,
            "status": "sufficient",
            "comparison": comparison,
            "method": estimate.method,
            "predicted_seconds": estimate.predicted_seconds,
            "model_extrapolated": estimate.extrapolated,
            "error_seconds": error,
            "absolute_error_seconds": abs(error),
        }


def _case_rows(case: BacktestCase) -> Iterator[dict[str, object]]:
    elevation = case.elevation
    base: dict[str, object] = {
        "target_distance_m": case.target_distance_m,
        "actual_distance_m": case.actual_distance_m,
        "target_ascent_m": case.target_ascent_m,
        "target_date": case.target_date.isoformat(),
        "evidence_count": case.evidence_count,
        "actual_seconds": case.actual_seconds,
        "elevation_evidence_count": elevation.evidence_count if elevation else None,
        "elevation_coefficient_s_per_m": elevation.coefficient_s_per_m if elevation else None,
        "elevation_extrapolated": elevation.extrapolated if elevation else None,
    }
    if case.status != "sufficient":
        yield {**base, "status": case.status, "comparison": "all_evidence"}
        return
    yield from _estimate_rows(base, "all_evidence", case.estimates, case.actual_seconds)
    for method, reason in case.unavailable_estimates.items():
        yield {
            **base,
            "status": "unavailable",
            "comparison": "all_evidence",
            "method": method,
            "reason": reason,
        }
    if elevation is None:
        return
    if elevation.status != "available":
        yield {
            **base,
            "status": "unavailable",
            "comparison": "adjusted_ascent",
            "reason": elevation.reason,
        }
        return
    yield from _estimate_rows(
        base, "known_ascent", elevation.baseline_estimates, case.actual_seconds
    )
    yield from _estimate_rows(
        base, "adjusted_ascent", elevation.adjusted_estimates, case.actual_seconds
    )


def write_report(
    cases: list[BacktestCase], output: Path, segment_cases: list[BacktestCase] | None = None
) -> None:
    """Write all-evidence, paired, and unavailable backtest results."""
    fieldnames = [
        "evidence_source",
        "target_distance_m",
        "actual_distance_m",
        "target_ascent_m",
        "target_date",
        "status",
        "evidence_count",
        "comparison",
        "method",
        "actual_seconds",
        "predicted_seconds",
        "model_extrapolated",
        "error_seconds",
        "absolute_error_seconds",
        "elevation_evidence_count",
        "elevation_coefficient_s_per_m",
        "elevation_extrapolated",
        "reason",
    ]
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", newline="", encoding="utf-8") as report_file:
        writer = csv.DictWriter(report_file, fieldnames=fieldnames)
        writer.writeheader()
        for source, source_cases in (("workouts", cases), ("segments", segment_cases or [])):
            for case in source_cases:
                writer.writerows({"evidence_source": source, **row} for row in _case_rows(case))


def _print_method_summary(cases: list[BacktestCase], comparison: str) -> None:
    errors: dict[str, list[float]] = {}
    for case in cases:
        if comparison == "all_evidence":
            estimates = case.estimates
        elif case.elevation is None or case.elevation.status != "available":
            continue
        elif comparison == "known_ascent":
            estimates = case.elevation.baseline_estimates
        else:
            estimates = case.elevation.adjusted_estimates
        for name, estimate in estimates.items():
            errors.setdefault(name, []).append(
                abs(estimate.predicted_seconds - case.actual_seconds) / case.actual_seconds * 100
            )
    for method, values in sorted(errors.items()):
        print(f"  {comparison} {method}: n={len(values)}, MAPE={sum(values) / len(values):.2f}%")


def print_backtest_summary(cases: list[BacktestCase], source: str) -> None:
    """Print target counts, coverage and per-method errors without writing a file."""
    print(f"Evidence source: {source}")
    for distance in RACE_TARGET_DISTANCES_M:
        group = [case for case in cases if case.target_distance_m == distance]
        sufficient = [case for case in group if case.status == "sufficient"]
        coverage = len(sufficient) / len(group) * 100 if group else 0
        print(
            f"{distance} m: {len(group)} targets, {len(sufficient)} sufficient, "
            f"{len(group) - len(sufficient)} insufficient, coverage {coverage:.1f}%"
        )
        for comparison in ("all_evidence", "known_ascent", "adjusted_ascent"):
            _print_method_summary(sufficient, comparison)


def _print_estimates(label: str, estimates: dict[str, RaceEstimate]) -> None:
    for name, estimate in estimates.items():
        extrapolation = " (extrapolated)" if estimate.extrapolated else ""
        print(f"  {label} {name}{extrapolation}: {estimate.predicted_seconds:.1f} s")


def _print_prediction_result(distance: int, result: RaceEvaluation, source: str = "") -> None:
    print(f"{distance} m{source}: {result.status}")
    for method, reason in result.unavailable_estimates.items():
        print(f"  {method} unavailable: {reason}")
    if result.status != "sufficient":
        for limitation in result.limitations:
            print(f"  {limitation}")
        return
    _print_estimates("all_evidence", result.estimates)
    elevation = result.elevation
    if elevation is None:
        return
    if elevation.status != "available":
        print(f"  elevation unavailable: {elevation.reason}")
        return
    print(
        f"  elevation calibration: {elevation.coefficient_s_per_m:.3f} s/m, "
        f"{elevation.evidence_count} efforts; extrapolated: {elevation.extrapolated}"
    )
    _print_estimates("known_ascent", elevation.baseline_estimates)
    _print_estimates("adjusted_ascent", elevation.adjusted_estimates)


def print_predictions(
    workouts: pd.DataFrame,
    efforts: list[RaceEffort],
    expected_ascent_m: float,
    heart_rate_samples: pd.DataFrame | None = None,
) -> int:
    """Print four estimates as of the most recently completed workout."""
    if "endDateUtc" not in workouts.columns or workouts["endDateUtc"].dropna().empty:
        print("No completed workout with a known UTC end time.", file=sys.stderr)
        return 1
    timestamp = pd.Timestamp(workouts["endDateUtc"].max())
    timestamp = (
        timestamp.tz_localize("UTC") if timestamp.tzinfo is None else timestamp.tz_convert("UTC")
    )
    cutoff = timestamp.tz_localize(None).to_pydatetime()
    completed = [
        effort
        for effort in efforts
        if effort.end is not None and effort.start <= effort.end <= cutoff
    ]
    print(f"As of {cutoff.isoformat()} UTC; expected ascent: {expected_ascent_m:g} m")
    print("Experimental estimates; the elevation association is not a validated correction.")
    evaluator = RaceTimeEvaluator()
    for distance in RACE_TARGET_DISTANCES_M:
        result = evaluator.evaluate(completed, distance, cutoff, expected_ascent_m)
        _print_prediction_result(distance, result)
    print("Experimental GPS-segment candidates include Riegel p10, Critical Speed and HR pace.")
    for distance, result in evaluate_segment_predictions(
        workouts, cutoff, expected_ascent_m, heart_rate_samples
    ).items():
        _print_prediction_result(distance, result, " segments")
    return 0


def main() -> int:
    args = parse_args()
    if not args.export_zip.is_file():
        print(f"Export ZIP not found: {args.export_zip}", file=sys.stderr)
        return 1
    with ExportParser() as parser:
        parsed = parser.parse(str(args.export_zip))
    efforts = race_efforts_from_workouts(parsed.workouts)
    heart_rate_samples = parsed.records_by_type.get("HeartRate", pd.DataFrame())
    if args.predict:
        return print_predictions(
            parsed.workouts, efforts, args.expected_ascent_m, heart_rate_samples
        )
    cases = RaceTimeEvaluator().backtest(efforts)
    print(f"Export efforts: {len(efforts)}")
    print_backtest_summary(cases, "workouts")
    print("Evaluating GPS segments; this can take a while for large exports.", flush=True)
    segment_cases = backtest_segment_efforts(
        parsed.workouts, cases, heart_rate_samples=heart_rate_samples
    )
    print_backtest_summary(segment_cases, "segments")
    if args.output is not None:
        write_report(cases, args.output, segment_cases)
        print(f"Report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
