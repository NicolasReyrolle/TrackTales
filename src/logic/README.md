# Race-time evaluation

This module compares experimental predictions with later running workouts from an Apple Health
export. It is not a validated race predictor: a workout or a fast segment may be easy training
rather than a maximal effort. In particular, extrapolation from training to a race, and from
short efforts to a marathon, remains uncertain. No user-interface feature, confidence interval,
accuracy guarantee, weather correction, or automatic release decision is provided here.

## Running locally

From the project root:

```powershell
python -m tools.evaluate_race_times .\export.zip
python -m tools.evaluate_race_times .\export.zip --output .\output\race_time_backtest.csv
python -m tools.evaluate_race_times .\export.zip --predict --expected-ascent-m 150
```

Backtesting prints aggregate results without creating a report file by default. `--output`
explicitly writes a CSV containing individual workout dates and times: treat it as private
health data. The analysis uses the local export and makes no external service calls. The ZIP is
read using the existing streaming export parser. The actual-distance segment backtest may be
slow on a large export because it searches each prior route for each historical target.

`--predict` prints both workout-based and segment-based estimates as of the last workout with
a known UTC end; it does not write the backtest CSV. `--expected-ascent-m`
is the expected **total ascent**, in metres, of each target course; it defaults to 0, meaning
flat rather than unknown. It must be finite and non-negative and applies only to prediction.

For code using `RaceTimeEvaluator.evaluate`, pass completed `RaceEffort` objects, a target
distance in metres, an evaluation date and, optionally, expected ascent in metres. The
returned `RaceEvaluation` includes evidence status and count, estimates, limitations and the
separate elevation comparison. `evaluate` filters on start time but does not itself verify
that each supplied workout has finished; callers must do so. The CLI prediction and historical
backtests explicitly require known end times.

## Evidence and cutoffs

- Only running workouts with valid positive distance and duration and at least 80% GPS time
  coverage qualify. Route parts are preferred to the merged legacy route. Coverage uses the
  existing `WorkoutRoute.calculate_time_coverage` behavior: gaps over 30 seconds without speed
  data are uncovered, but a long gap with endpoint speed can still count as covered. Therefore
  this threshold does not prove that a route has no interruptions. Workout and segment
  durations may also reflect pauses differently; no explicit pause adjustment is made.
- Each target is compared with earlier workouts whose known end is **strictly before** the
  target workout starts. Overlapping workouts, unknown end times and future workouts cannot
  supply backtest evidence. Target workouts themselves must pass the GPS and validity checks.
- All prior qualifying workouts are retained, including stale workouts; recency weights are
  `0.5 ** (age_in_days / 180)`. This deliberately departs from issue #428's 90-day cutoff and
  stale-data rejection. Old evidence can still yield an estimate and is not proof of current
  capability.
- Three qualifying efforts are normally required. Exactly one is sufficient only when it is
  within the comparable target band; exactly two are insufficient. At least one effort must
  be at least half the target distance, and extrapolation from the longest effort must not
  exceed 2×. Shorter efforts can still contribute once the requirement is met.
- Backtest target bands are 5 km and 10 km ±20%, and half marathon (21,097 m) and marathon
  (42,195 m) ±10%. Each prediction is made for the **actual** target workout distance, not the
  nominal band distance. Band tolerance is also used for the single-comparable-effort rule.

### GPS segment comparison

The segment backtest is separate from the whole-workout backtest: it does not combine a
workout with its own segment or count multiple segments from one workout. For each historical
target, it finds the fastest segment of **half that target's actual distance** in each
qualifying prior workout. It reuses the existing best-segment search, route trace splitting and
workout distance scaling. The segment end points are recorded GPS points, so the distance can
overshoot the requested length by one sample interval; the selected duration is assigned to
the requested length. Segment dates and weather are inherited from the parent workout, and
the whole parent workout must have ended before the target starts. GPS points outside the
parent workout's recorded time bounds are clipped before coverage and segment search.

The existing search can bridge an unsampled gap, including a long gap with recorded endpoint
speed, and distance scaling may compensate for GPS interruptions. Neither a fast segment nor
its selected time proves an all-out effort. It may also include pauses or descending terrain.
The comparison uses workout targets, not independent race results. Each fixed-target segment
set has the same requested distance, so a linear duration-versus-distance fit is unavailable.

## Candidate methods

Each method receives the same eligible evidence and recency weights:

1. **Recent pace baseline:** weighted median of `duration / distance`, multiplied by target
   distance. This is the simple comparison baseline, not a race-performance guarantee.
2. **Linear pace:** recency-weighted least-squares fit of duration against distance, including
   an intercept. An undefined fit or non-positive prediction is omitted.
3. **Riegel:** for each effort, compute `duration * (target_distance / effort_distance) **
   1.06`, then take the weighted median.
4. **VDOT-style:** compute a Daniels/Gilbert-style oxygen-cost value for each effort using
   its speed and duration; use the weighted median, and solve for target duration by bisection.
   The computation assumes the evidence has the meaning of a comparable performance, which
   is not guaranteed for training runs.

The weighted median is the first value whose cumulative sorted weight reaches half the total.
Methods can be unavailable independently. Each uses recorded workout or segment durations,
not a classification of race effort or physiological fitness.

## Experimental elevation comparison

The original `all_evidence` estimates do not change with target ascent. A separate comparison
uses only completed eligible evidence with known non-negative ascent. Missing ascent is not
zero. The calibration requires at least 20 efforts, variation in ascent per kilometre, and a
positive finite fitted coefficient.

It fits `seconds_per_km = intercept + b_distance * distance_km + b_ascent * ascent_m_per_km`
using recency-weighted least squares. The fitted `b_ascent` has units seconds per metre. For
each eligible effort, subtract `b_ascent * effort_ascent_m` from its duration. Apply each
candidate to those adjusted efforts, then add `b_ascent * target_ascent_m`. The report also
includes unadjusted `known_ascent` estimates based on precisely the same evidence, so the
adjusted and unadjusted comparisons can be paired.

When evidence distances vary, distance and ascent must vary independently enough for the
two-predictor fit. When every evidence distance is identical, as in the segment comparison,
the model instead fits pace against ascent per kilometre and an intercept; no distance
coefficient can be estimated. The segment fit remains experimental and can be affected by
how fastest segments are selected.

If calibration or adjusted durations are invalid, adjustment is unavailable with a reason;
it is never silently replaced by the unadjusted estimate. The extrapolation flag indicates
target ascent per kilometre outside the observed range; such extrapolation is allowed but
especially uncertain. Backtests use the target workout's recorded ascent retrospectively,
assuming it was known before the target. That assumption is not proof that it was actually
available then.

This is an observed association, not a demonstrated causal elevation correction. Descent,
gradient distribution, terrain, training intensity, pauses, measurement noise and weather
can all confound it. Total ascent alone does not capture the course profile. Temperature and
humidity, when present, are retained as context; no weather correction is performed.

## Report and release criteria

The console shows each evidence source and target band, the number of eligible target
workouts, sufficient and insufficient cases, coverage (`sufficient / targets`), and each
available method's sample count and mean absolute percentage error (MAPE). A band with no
targets is shown explicitly. Elevation comparisons use paired known-ascent cases when
available. Coverage is undefined for zero targets; the console displays 0% in that case.

The optional CSV contains `evidence_source` (`workouts` or `segments`), target band and
actual distance, target date and ascent, status, evidence count, `comparison`, method, actual
and predicted seconds, signed and absolute error, elevation calibration count, coefficient,
extrapolation flag and an unavailable reason where applicable. Insufficient cases remain in
the report. `all_evidence`, `known_ascent`, and `adjusted_ascent` identify the comparison;
rows from different evidence sources must not be pooled as independent target workouts.

The provisional candidate is **Riegel using GPS segments**, with the ascent adjustment shown
separately where available. The agreed **candidate release gates**, to be checked separately per distance and evidence
source, are at least 30 target workouts, at least 80% prediction coverage, MAPE at most 10%,
and MAPE no worse than the recent-pace baseline on the same target cases. These are engineering
gates, not statistical guarantees. Passing them on training workouts alone would not establish
competitive-race accuracy. The candidate is not approved for release merely by being selected.

## Issue #428 acceptance status

- **Implemented:** local export-based comparison of four distances and candidate methods,
  actual-distance historical targets, strictly prior completed evidence, explicit
  insufficient cases, distance/extrapolation safeguards, GPS coverage, optional local report,
  and experimental elevation comparison. Tests exercise these rules and the segment path.
- **Partially met:** GPS and pause handling reuse existing coverage and search semantics and do
  not detect every interruption. Weather is context only. Backtests compare workout times,
  not proven all-out races. Per-distance release validation depends on adequate cases and a
  selected candidate.
- **Not met by explicit decision:** the original 90-day cutoff and stale-evidence rejection
  are replaced with all-history recency weighting. The selected segment-based Riegel method
  remains provisional, not approved for release.
- **Privacy:** no report is persisted by default; specifying `--output` deliberately creates
  a local file containing derived personal workout data. This opt-in differs from a strict
  reading of “no new persistent data.”
