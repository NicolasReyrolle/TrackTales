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
The separate Critical Speed candidate uses the fastest prior GPS segments at 1, 3, 5, 10, and
21.1 km to fit `distance = CS * duration + D′`. It requires three distinct completed workouts
and three segment distances, normalizes segment weights within each workout, and applies the
same two-times extrapolation limit. Its distances are configured in `logic/constants.py`.
These training segments are not standardized all-out Critical Speed tests, so fitted CS and D′
are experimental proxies, not validated physiological measurements.

The segment-specific HR candidate uses the average of valid heart-rate samples attached to the
selected GPS segment's points. The existing nearest-sample route enrichment is shared by the UI
and local evaluator. It fits segment speed against segment average HR, but uses the HR band for
the **full target race distance** when estimating target speed. The observed workout maximum
still comes from completed workout statistics in the preceding 180 days, including workouts
without GPS. If three valid segment-HR observations are unavailable or the fit is invalid, this
candidate is unavailable; it never substitutes the parent workout's average HR. Extrapolation
beyond observed segment-HR values is allowed and flagged, as in the workout-HR model.

## Candidate methods

Each method receives eligible evidence with recency weighting. Segment-only methods use separate
segment evidence:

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
5. **Fast-segment Riegel (`riegel_p10`):** for segment evidence only, take the weighted 10th
   percentile of the individual Riegel predictions instead of their weighted median. Sort
   predicted durations from fastest to slowest and select the first whose cumulative recency
   weight reaches 10% of the total. This is a percentile, not an average of the fastest 10%.
   It is a provisional candidate and is reported alongside the original median Riegel.
6. **Critical Speed (`critical_speed`):** for segment evidence only, fit distance against time
   by weighted least squares and predict `(target_distance - D′) / CS`. Multiple distances from
   one parent workout share that workout's recency weight. Non-positive CS, negative D′,
   insufficient distinct workouts/distances, or excessive extrapolation make the candidate
   unavailable. It is not available from whole-workout evidence.
7. **Heart-rate-conditioned pace (`heart_rate`):** for workout evidence only, fit running speed
   against workout average HR using recency-weighted least squares. The target HR is the midpoint
   of the configured band multiplied by the highest valid workout `maximumHeartRate` recorded
   in the preceding 180 days; that max-HR observation can come from a completed workout without
   GPS, while speed calibration still requires GPS-qualified evidence. If no such observed
   maximum exists, or HR calibration evidence cannot fit, no estimate is returned. The
   provisional bands are 95–100% for 5 km, 90–95% for
   10 km, 85–90% for half marathon, and 80–85% for marathon; they are editable heuristics, not
   established universal recommendations. Extrapolation beyond the observed average-HR range is
   allowed at the user's request and explicitly flagged in output and CSV. This observed workout
   maximum is not a physiological HRmax. Resting HR is not used. Actual distances within a
   configured race-distance target band use that category; custom distances outside those bands
   do not receive this candidate.
8. **Segment-HR-conditioned pace (`segment_heart_rate`):** for GPS-segment evidence only, fit
   segment speed against the average HR of the selected segment, using nearest Apple Health HR
   samples attached to its GPS points. The target HR band is selected from the full target race
   distance, not the shorter segment distance. At least three valid segment-HR observations are
   required. Missing segment HR makes this candidate unavailable; workout-average HR is not a
   fallback. It shares the observed-workout-maximum lookback, provisional HR bands, recency
   weighting, and flagged out-of-range extrapolation behavior described above. The HR band
   evidence does not validate this new segment-specific fit.

The weighted median is the first value whose cumulative sorted weight reaches half the total.
Methods can be unavailable independently. Each uses recorded workout or segment durations,
not a classification of race effort or physiological fitness.
The faster percentile can be influenced by a single unusually fast or poorly measured segment.
It retains the same GPS, evidence-count and extrapolation rules as the other segment methods.

The HR bands are deliberately provisional. Best and Braun (2017; DOI
[`10.14814/phy2.13256`](https://doi.org/10.14814/phy2.13256)) examined race heart rates in
111 men at half-marathon and marathon events and observed second-half HR drift; that study does
not establish target bands for 5 km or 10 km. Lee et al. (2020; DOI
[`10.14198/jhse.2020.152.10`](https://doi.org/10.14198/jhse.2020.152.10)) used 88% of
age-predicted HRmax for a marathon-intensity lab effort in 23 master runners, not as a universal
race prescription. Smyth et al. (2022; DOI
[`10.1007/s40279-022-01680-5`](https://doi.org/10.1007/s40279-022-01680-5)) found substantial
variability in marathon durability among 82,303 recreational runners. These studies support
caution and individual variability, not the exact four bands above.

Critical Speed methods also remain unsettled. Anderson et al. (2026; DOI
[`10.1007/s40279-026-02410-x`](https://doi.org/10.1007/s40279-026-02410-x)) report no consensus
on optimal CS measurement or modelling protocols. Walt et al. (2025; DOI
[`10.1123/ijspp.2024-0330`](https://doi.org/10.1123/ijspp.2024-0330)) found a power-law model
more accurate than a CS model for their 400–10,000 m multi-level dataset. Neither result
validates fitting CS from non-maximal GPS training segments or extrapolating it to an individual
marathon.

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

## Report and interpretation

The console shows each evidence source and target band, the number of eligible target
workouts, sufficient and insufficient cases, coverage (`sufficient / targets`), and each
available method's sample count and mean absolute percentage error (MAPE). A band with no
targets is shown explicitly. Elevation comparisons use paired known-ascent cases when
available. Coverage is undefined for zero targets; the console displays 0% in that case.

The optional CSV contains `evidence_source` (`workouts` or `segments`), target band and
actual distance, target date and ascent, status, evidence count, `comparison`, method, actual
and predicted seconds, a model-specific extrapolation flag, signed and absolute error, elevation
calibration count, coefficient, elevation extrapolation flag and an unavailable reason where
applicable. Insufficient cases remain in
the report. `all_evidence`, `known_ascent`, and `adjusted_ascent` identify the comparison;
rows from different evidence sources must not be pooled as independent target workouts.

The provisional candidate remains **segment-based Riegel at the weighted 10th percentile**.
The six segment candidates presented by the Running > Performance predictions tab are recent
pace baseline, median Riegel, Riegel p10, VDOT-style, Critical Speed and segment-HR-conditioned
pace; linear pace is not estimable from the fixed-length segment evidence. This presentation is
not a validation or release decision. Riegel p10 remains an intentionally fast scenario, not an
established best estimate. No numeric release threshold is imposed.

## Performance predictions tab

The Running tab groups Statistics, Best segments and Performance predictions. The prediction
matrix shows the six segment candidates across 5 km, 10 km, half marathon and marathon. It uses
the end of the selected global date range as an inclusive analysis cutoff, while retaining all
eligible earlier history and its recency weighting; the range's start does not remove evidence.
Each workout's end date is compared in its own exported local offset before UTC evaluation.
For mixed offsets, the UTC analysis cutoff is the latest end-of-day instant among offsets in
the retained history. If a local end timestamp is unavailable but a UTC timestamp exists, its
UTC date is used and a warning is logged.
Without an end date, the analysis is anchored to the latest relevant completed GPS effort;
older exports do not reflect current condition in real time. The results show the saved analysis
cutoff and latest relevant effort dates in UTC, which can differ from export-local calendar dates.
If there is no relevant effort, its date is shown as unavailable.

Expected ascent (D+) is entered as a non-negative integer in the displayed elevation unit. When
units change, the displayed value is rounded and subsequent calculations use that integer. It
defaults to zero, which displays the unadjusted `all_evidence` estimates.
A positive D+ requests `adjusted_ascent` estimates and never falls back to unadjusted values when
the experimental calibration is unavailable. The table shows estimated durations, with evidence,
extrapolations and per-cell unavailability explained in tooltips. Changing the date range marks
displayed results stale until recalculated. The UI converts the user's elevation unit to metres
before evaluation. When elevation calibration is unavailable, the affected method tooltips
explain the calibration failure rather than attributing it to the method's own evidence.

The candidate was explored against a small number of user-identified competitions, with only
previously completed workouts used as evidence. In that limited comparison, the faster
percentile improved the results overall, but substantially overestimated one race time. The
current ascent adjustment worsened the overall comparison; this does not establish that
elevation itself is irrelevant. Choosing a candidate after examining these same races can
optimistically bias the observed error. More comparisons, including a future competition,
are needed before making stronger claims.

Competition labels are not read by this tool. Its current backtest groups qualifying workouts
into the documented distance bands and does not establish whether a workout was a competition.
Identifying competitions and directly evaluating arbitrary race distances remain future work.

## Presentation scope and follow-up

The current interface for this analysis is the local command-line tool. Backtest summaries group
results by the four target-distance bands, evidence source and comparison type; the optional CSV
is long-form, with separate rows for each target, method and comparison. Prediction mode prints
the available workout-based and segment-based estimates for each target distance. No interactive
prediction view or distance-by-method cross-table is implemented.

A separate future issue will cover presenting the six GPS-segment methods in a cross-table
against target distances, with the ascent-adjusted comparison made clear. That presentation work
is intentionally outside this evaluation issue; the methods and their evidence sources,
availability conditions, extrapolation flags and ascent comparisons are documented above.

## Issue #428 acceptance status

- **Implemented:** local export-based comparison of four distances and candidate methods,
  actual-distance historical targets, strictly prior completed evidence, explicit
  insufficient cases, distance/extrapolation safeguards, GPS coverage, optional local report,
  experimental elevation comparison, GPS-segment Critical Speed, workout-HR-conditioned pace,
  and segment-HR-conditioned pace. Tests exercise these rules and the segment path.
- **Partially met:** GPS and pause handling reuse existing coverage and search semantics and do
  not detect every interruption. Weather is context only. The built-in backtest compares
  workout times, not identified races. The selected candidate remains experimental.
- **Not met by explicit decision:** the original 90-day cutoff and stale-evidence rejection
  are replaced with all-history recency weighting. The original objective release criteria
  are not defined because numeric release thresholds were explicitly removed.
- **Privacy:** no report is persisted by default; specifying `--output` deliberately creates
  a local file containing derived personal workout data. This opt-in differs from a strict
  reading of “no new persistent data.”
- **Deferred to a separate issue:** an interactive cross-table of target distances and candidate
  evaluation methods, focused on GPS-segment candidates and their experimental ascent-adjusted
  comparisons.
