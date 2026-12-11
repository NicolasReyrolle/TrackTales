"""Shared builders for race-time evaluator tests."""

from datetime import datetime, timedelta

from logic.race_time_evaluator import RaceEffort


def _effort(
    *,
    distance_m: float,
    duration_s: float,
    start: datetime,
    gps_coverage: float = 1.0,
    elevation_gain_m: float | None = None,
    temperature_c: float | None = None,
    humidity_pct: float | None = None,
    end: datetime | None = None,
    average_hr_bpm: float | None = None,
    maximum_hr_bpm: float | None = None,
) -> RaceEffort:
    return RaceEffort(
        distance_m=distance_m,
        duration_s=duration_s,
        start=start,
        gps_coverage=gps_coverage,
        elevation_gain_m=elevation_gain_m,
        temperature_c=temperature_c,
        humidity_pct=humidity_pct,
        end=end if end is not None else start + timedelta(seconds=duration_s),
        average_hr_bpm=average_hr_bpm,
        maximum_hr_bpm=maximum_hr_bpm,
    )


def _calibration_efforts(evaluation_date: datetime) -> list[RaceEffort]:
    efforts = []
    for i in range(24):
        distance_m = (5 + i % 4) * 1000.0
        ascent_m = (i // 4) * 10.0
        pace_per_km = 300 + 2 * ascent_m / (distance_m / 1000)
        efforts.append(
            _effort(
                distance_m=distance_m,
                duration_s=pace_per_km * distance_m / 1000,
                elevation_gain_m=ascent_m,
                start=evaluation_date - timedelta(days=i + 1),
            )
        )
    return efforts
