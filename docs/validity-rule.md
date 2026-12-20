# Validity rule

A recorded scenario only counts if the recording shows what it is meant to show. This rule decides that. It uses
the recording and nothing else.

## The rule

The rule is **frozen** (`validity.status: frozen`, version 1) for six faults, listed in `validity.covers`:
slow_db_query, memory_leak, queue_backlog, network_latency, bad_code_deploy and bad_config_deploy. A scenario of any
other fault is **not covered** (see "Scenarios that are not covered"). A covered scenario is valid or invalid.

A scenario is **valid** if both checks pass.

**a. Alert check.**

- The alert in the snapshot meta (`alert_text`) matches the scenario's alert in `faults/catalog.yaml` (same text,
  ignoring case and spaces; the alert of the target service where the fault has per-service alerts).
- Its trigger time (`alert_ts`) is inside the fault window. The recorder stores `fault_start_ts` and `fault_s` in
  the meta. The alert must come at least `validity.alert_min_after_fault_s` after the fault started and at most
  `fault_s + validity.alert_slack_s` after it.

**b. Symptom check.** At least one signal for that fault moves clearly from the pre-fault baseline during the
fault window. The signals and their thresholds are in `faults/catalog.yaml`, under `symptom.signals` for each
fault. They are fixed before recording. A signal is one of:

- **metric**: the max, min, mean or last value in the fault window against the baseline mean, as a ratio or as a
  crossing of an absolute value (the baseline must be on the other side of it);
- **log**: at least N lines of a given severity containing one of the listed patterns, at a rate several times the
  baseline rate;
- **span**: the p95 duration or the error share of a service's spans, compared like a metric.

The baseline is the window before `fault_start_ts`, without its first minute. The fault window runs from
`fault_start_ts` to `alert_ts`. Where a threshold depends on the strength of the fault, the catalog gives one
value per strength level.

## What the rule never does

- It never uses an agent, a baseline or an LLM result. `rca/validity.py` imports no LLM client, and
  `tests/test_validity.py` checks that. Validity is decided from the SQLite snapshot and the two YAML files.
- It is never changed after an agent score on the holdout exists. A score that was produced under one rule must not
  be compared with a score under another.

## Timing: when the rule may change

1. Record the tune scenarios first.
2. Calibrate the thresholds marked `todo: true` using those tune recordings only (and not the holdout, and not any
   agent result). `python -m rca.validity --todo` lists them.
3. List the faults whose signals have no `todo` left in `validity.covers`, set `validity.status` to `frozen` in
   `faults/catalog.yaml`, and commit. `tests/test_validity.py` fails if a covered fault still has a `todo`.
4. Only then record the holdout, and only for the covered faults.

Steps 1 to 3 are done for the six covered faults. The other four (db_pool_exhausted, dependency_failure,
cache_stampede, cpu_saturation) have no tune recordings, so their signals stay `todo` for a later version. That
extension follows the same steps, raises `validity.version` to 2, and does not change a threshold of the six faults.

The checker prints `[rule draft]` after every line while the status is not `frozen`.

## Invalid scenarios

An invalid scenario is **not deleted**. It stays in the results, marked `invalid` with the reasons. The runner does
not run a method on it and does not score it. The report lists every invalid scenario with its reason and states
the count (`Scenarios: N scored, M invalid (not scored)`). The final report of a study must give that count.

If many scenarios of one fault are invalid, the fix is to change the fault or its strength **before the holdout is
recorded**, not to relax the rule afterwards.

## Scenarios that are not covered

A snapshot of a fault that is not in `validity.covers` is not judged: its thresholds are guesses, so "valid" or
"invalid" would mean nothing. The checker prints `NOT COVERED`, and this does not change the exit code. The runner does
not run a method on it and does not score it. The report lists these scenarios apart from the invalid ones, with their
own count.

## Using it

```bash
python -m rca.validity snapshots/recorded     # one line per snapshot; exit code 1 if any is invalid
python -m rca.validity --todo                 # what is not calibrated: accepted settings and later-version signals
make check-valid                              # the same, on snapshots/recorded
make check-snapshot ID=slow_db_query_v1       # leak check, validity check and parity test on one file
python -m rca.eval.runner --method rules      # invalid and not covered snapshots are skipped and listed
```

`check_snapshot(path)` in `rca/validity.py` returns `valid`, `covered` (False if the frozen rule does not judge the
fault; `valid` is then False too), `reasons` (why it is invalid or not covered, or which signals moved) and `measured`
(the numbers behind each signal).

## Calibration record

These eight signals are calibrated (`basis: measured`). The rule was frozen with these values.

**Data:** 17 tune snapshots, v1, v2 and v6 of slow_db_query, memory_leak, queue_backlog, network_latency and
bad_code_deploy, and v1 and v2 of bad_config_deploy (it has no strength setting). No holdout recording and no agent
result was used.

| Signal | Threshold | Noise | Weakest observed fault | Margin: fault / threshold | Margin: threshold / noise |
|---|---|---|---|---|---|
| `slow_db_query.db_p95` | 3.7x | 1.03x | 13.1x (v1) | 3.5 | 3.6 |
| `memory_leak.mem` | 1.75x | 1.01x | 3.04x (v2) | 1.7 | 1.7 |
| `queue_backlog.queue` | 20 jobs | 2 jobs | 264 jobs (v6) | 13.2 | 10 |
| `queue_backlog.job_p95` | 8x | 2.16x | 30.3x (v6) | 3.8 | 3.7 |
| `network_latency.api_p95_ratio` | 21x | 1.91x | 233x (v6) | 11.1 | 11.0 |
| `bad_code_deploy.bug_log` | 20 lines | 0 lines | 396 lines (v6) | 19.8 | 20 |
| `bad_config_deploy.target_log` | 37 lines | 0 lines | 1,347 lines (v1) | 36.4 | 37 |
| `bad_code_deploy.order_errors`, strength 0.4 | 0.08 | 0 | 0.157 (v6) | 2.0 | noise is 0 |
| `bad_code_deploy.order_errors`, strength 0.7 | 0.13 | 0 | 0.255 (v1) | 2.0 | noise is 0 |
| `bad_code_deploy.order_errors`, strength 1.0 | 0.22 | 0 | 0.443 (v2) | 2.0 | noise is 0 |

**Method:**

- Noise is the largest baseline-only value in all 17 snapshots. For a ratio it is the larger of max/mean and
  max/median of the baseline.
- The threshold is the geometric mean of the noise and the weakest observed fault, rounded. For log signals, zero
  noise lines count as 1.
- `order_errors`: the noise is exactly 0, so there is no geometric mean. The threshold is half the observed value at
  each strength.
- `queue`: the geometric mean is 23, but the threshold stays at 20. The weakest holdout case (strength 0.4 at low
  traffic) is estimated at only about 80 jobs, and 20 is still 10 times the noise.

**Global settings: accepted, not calibrated.** They were checked on the same 17 snapshots. None of them decides a
result there, so the recordings cannot say what the best value is. The current values were accepted as reasonable.

| Setting | Value | Measured on the 17 snapshots | Values that change no result |
|---|---|---|---|
| `alert_min_after_fault_s` | 60 s | the alert comes 180 to 191 s after the fault starts | 0 to 180 |
| `alert_slack_s` | 120 s | the alert comes 0 to 11 s later than `fault_s` (median 0) | 11 and up |
| `min_points` | 4 | fewest metric points: 16 in the baseline, 12 in the fault window; fewest spans: 2,288 and 1,563 | 1 to 12 |
| `log_rate_ratio` | 3 | never used: all 5 log checks have 0 matching baseline lines | any (1 to 1,000 tested) |

**Limits of this calibration:**

- Each `order_errors` strength and each `target_log` service rests on one recording.
- Strength 0.4 with low traffic is not measured. v6 was recorded at normal traffic.
- The tune scenarios pass by construction: the thresholds were set below their values. That they are valid is not
  evidence that the rule works on new recordings.
- `network_latency.api_span_p95` is borderline in `network_latency_v6`: 1,016 ms against its alert threshold of
  1,000 ms. It may fail in a holdout scenario at strength 0.4. The other two signals of that fault have wide margins.
- `log_rate_ratio` has only been exercised by a unit test, not by a recording.
- The signals of db_pool_exhausted, dependency_failure, cache_stampede and cpu_saturation that are marked
  `todo: true` are not calibrated. The frozen rule does not cover these faults.

## Limits

- The alert is scheduled by the recorder (`fault_s` after the fault starts). Nothing reads it from an alerting
  system, so the alert check proves the timing and the text, not that a real alert rule fired. The symptom check
  is what shows the fault is visible.
- A snapshot recorded before this rule has no `fault_start_ts` and is invalid. Record it again.
- The thresholds of the covered faults are measured or taken from the alert text (see "Calibration record"). They
  rest on few recordings, so a result of "invalid" can still mean the threshold is wrong, not the recording. The
  threshold stays as it is all the same, and the report gives the count.
- "Any one signal" is a low bar on purpose. It rejects a scenario that has no visible effect, and does not claim
  the effect is easy to find.
