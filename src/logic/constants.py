"""Shared data-processing constants and candidates for future user settings."""

PANDAS_ISO8601_FORMAT = "ISO8601"

# Route-derived elevation gain estimation (used when a workout has no recorded elevation).
# Number of GPS altitude samples used by the moving median filter. Increasing this smooths
# more noise but can erase short climbs; decreasing it preserves detail but leaves more noise.
ELEVATION_SMOOTHING_WINDOW = 9

# Minimum climb/descent in meters to be considered real rather than GPS altitude noise.
# Increasing this filters more small climbs; decreasing it counts smaller changes but risks
# treating GPS noise as elevation gain.
ELEVATION_NOISE_THRESHOLD_M = 3.0

# Altitudes within this distance of 0 m are treated as "no altitude data". Increasing it can
# discard valid near-sea-level altitude; decreasing it can treat zero-level sensor noise as data.
ALTITUDE_ZERO_TOLERANCE_M = 1e-9

# Minimum fraction of workout time covered by GPS before route-distance scaling is applied.
# Increasing this skips scaling for more partial traces; decreasing it scales more partial traces,
# which can compensate for interruptions but may overstate distances when route data is missing.
MIN_GPS_TIME_COVERAGE_FOR_SCALING = 0.8

# Longest gap in seconds between two points without GPS speed that still counts as covered.
# Without speed, distance is a straight line, which cannot capture an unrecorded detour.
MAX_UNSAMPLED_COVERED_GAP_S = 30.0

# Route-normalization settings candidates for a future user settings UI.
# Maximum deviation of the scale factor from 1.0 accepted when GPS distance exceeds the workout
# summary. Increasing this normalizes larger GPS over-counts; decreasing it leaves more routes
# unscaled, which can retain GPS over-count in segment distances.
MAX_REALISTIC_DISTANCE_SCALE_DEVIATION = 0.10

# Upper scale factor accepted for GPS under-counts caused by recording interruptions. Increasing
# this accepts and stretches larger GPS shortfalls (but risks scaling corrupt/mismatched routes);
# decreasing it rejects more interrupted routes and leaves their segment distances unscaled.
MAX_GPS_INTERRUPTION_SCALE_FACTOR = 2.0

# Race-time evaluation settings candidates for a future user settings UI.
# Historical evidence cutoff. Zero retains all prior efforts; a positive value would retain only
# efforts within that many days. Exponential recency weighting then controls their influence.
RACE_EVALUATION_WINDOW_DAYS = 0

# Exponential recency half-life in days. An effort loses half its weighting after this interval;
# increasing this treats old efforts more similarly to recent efforts; decreasing it emphasizes
# recent performances and can reduce the effective historical sample size.
RACE_RECENCY_HALF_LIFE_DAYS = 180

# Fixed percentile defining the experimental segment-based Riegel p10 candidate. Lower
# percentiles favor faster efforts and are more sensitive to unusually fast segments; changing
# this value would also require renaming the candidate and updating its documentation.
RACE_FAST_SEGMENT_QUANTILE = 0.10

# Fixed GPS segment distances used to fit the experimental Critical Speed model. More distances
# add route searches and can include longer, slower training efforts; fewer distances reduce
# coverage and the variety of durations available for fitting.
RACE_CRITICAL_SPEED_SEGMENT_DISTANCES_M = (1000, 3000, 5000, 10000, 21100)

# Observed workout maximum heart rate is not a physiological maximum; the model uses the highest
# valid workout statistic in this lookback window. Increasing the window admits older values.
RACE_HEART_RATE_MAX_WINDOW_DAYS = 180
RACE_HEART_RATE_MAX_VALID_BPM = 250.0

# Provisional configurable race-effort bands, represented as fractions of observed workout HRmax.
# These are heuristics, not universal or scientifically validated race targets.
RACE_HEART_RATE_TARGET_BANDS = {
    5000: (0.95, 1.00),
    10000: (0.90, 0.95),
    21097: (0.85, 0.90),
    42195: (0.80, 0.85),
}

# Minimum number of qualifying recent efforts required for a race estimate.
# Increasing this makes estimates more conservative; decreasing it increases speculative coverage.
RACE_MIN_EVIDENCE_EFFORTS = 3

# Minimum completed running workouts with known ascent used to fit the experimental elevation
# model. Increasing this reduces sensitivity to small samples but yields fewer adjusted estimates.
RACE_MIN_ELEVATION_CALIBRATION_EFFORTS = 20

# Default expected race ascent in metres. Higher values request a hillier target course; zero
# represents a flat target rather than an unknown course profile.
RACE_DEFAULT_EXPECTED_ASCENT_M = 0.0

# Minimum fraction of target distance represented by at least one effort.
# Increasing this prevents more short-effort extrapolation; decreasing it permits weaker evidence.
RACE_MIN_TARGET_DISTANCE_FRACTION = 0.5

# Maximum factor by which evidence may be extrapolated from the longest recent effort.
# Increasing this permits more extrapolation; decreasing it reports insufficient data more often.
RACE_MAX_EXTRAPOLATION_FACTOR = 2.0

# Canonical target distances and broad comparable-performance bands in metres.
# Limits are intentionally documentary and should not be treated as race-specific guarantees.
RACE_TARGET_DISTANCES_M = (5000, 10000, 21097, 42195)
RACE_TARGET_TOLERANCE_FRACTIONS = {
    5000: 0.20,
    10000: 0.20,
    21097: 0.10,
    42195: 0.10,
}
