# TrackTales - Tools

Utility scripts and tools for development, profiling, and testing.

The application analytics covered by the main project README include period trends,
seasonal patterns, training load, recovery recommendations, and Markdown summary
reports. The profiling tool below is focused specifically on the best-segments
calculation.

## Profile Best Segments

Performance profiling tool for the `get_best_segments()` method using [pyinstrument](https://github.com/jorenham/pyinstrument).

### Usage

**From project root:**

```bash
python -m tools.profile_best_segments
```

**From tools directory:**

```bash
python profile_best_segments.py
```

### Requirements

```bash
pip install pyinstrument
```

### Purpose

Identifies performance bottlenecks in the best-segments feature by profiling the `get_best_segments()` method against the real export sample (`tests/fixtures/export_sample.zip`).

### Output

The tool displays:

- Execution time and CPU time
- Call tree with time spent in each function
- Summary statistics for the top segments found

### Example Output

```text
Loading export from: .../tests/fixtures/export_sample.zip

Total workouts: 4
Running workouts: 1
Routes with GPS data: 4

Profiling get_best_segments()...
[pyinstrument flame graph output]

Result: 1 best segments found
            startDate  distance  duration_s
0 2025-09-16 16:14:50      1000       404.0
```

### Integration

Use this tool to:

- Monitor performance after algorithm changes
- Identify optimization targets
- Verify regression testing on performance

## Evaluate Race Times

`evaluate_race_times.py` compares experimental methods locally against running workouts and
GPS segments in an Apple Health ZIP. See the [race-time evaluation README](../src/logic/README.md)
for the methods, evidence rules, report, and important limitations. Experimental segment
Riegel p10, Critical Speed, workout-HR-conditioned and segment-HR-conditioned candidates are
shown alongside the other methods when their evidence is sufficient. The segment-HR candidate
uses heart-rate samples attached to the selected GPS segment; it is unavailable when
segment-level samples are missing and does not fall back to whole-workout average heart rate.

Backtest mode prints summary metrics grouped by target-distance band, evidence source and
comparison type. Its optional CSV is long-form, not a distance-by-method cross-table.
Prediction mode prints the available estimates for each target distance. An interactive
cross-table presentation is deferred to a separate issue.

```powershell
python -m tools.evaluate_race_times .\export.zip
```

The summary is printed without persisting a report. Add `--output` to explicitly write a
private CSV containing individual workout data. To print workout and segment estimates at the last
recorded workout, optionally supply expected **total ascent** in metres:

```powershell
python -m tools.evaluate_race_times .\export.zip --predict --expected-ascent-m 150
```
