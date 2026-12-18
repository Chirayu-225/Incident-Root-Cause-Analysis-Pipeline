# Validity rule

A recorded scenario only counts if the recording shows what it is meant to show. This rule decides that. It uses
the recording and nothing else.

## The rule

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
3. Set `validity.status` to `frozen` in `faults/catalog.yaml`, remove the TODOs, and commit.
4. Only then record the holdout.

The checker prints `[rule draft]` after every line while the status is not `frozen`.

## Invalid scenarios

An invalid scenario is **not deleted**. It stays in the results, marked `invalid` with the reasons. The runner does
not run a method on it and does not score it. The report lists every invalid scenario with its reason and states
the count (`Scenarios: N scored, M invalid (not scored)`). The final report of a study must give that count.

If many scenarios of one fault are invalid, the fix is to change the fault or its strength **before the holdout is
recorded**, not to relax the rule afterwards.

## Using it

```bash
python -m rca.validity snapshots/recorded     # one line per snapshot; exit code 1 if any is invalid
python -m rca.validity --todo                 # thresholds that are not calibrated yet
make check-valid                              # the same, on snapshots/recorded
make check-snapshot ID=slow_db_query_v1       # leak check, validity check and parity test on one file
python -m rca.eval.runner --method rules      # invalid snapshots are skipped and listed
```

`check_snapshot(path)` in `rca/validity.py` returns `valid`, `reasons` (why it is invalid, or which signals moved)
and `measured` (the numbers behind each signal).

## Limits

- The alert is scheduled by the recorder (`fault_s` after the fault starts). Nothing reads it from an alerting
  system, so the alert check proves the timing and the text, not that a real alert rule fired. The symptom check
  is what shows the fault is visible.
- A snapshot recorded before this rule has no `fault_start_ts` and is invalid. Record it again.
- Most thresholds are not measured yet (see the `basis` and `todo` fields in the catalog). Only the thresholds
  taken from the alert text (`basis: alert`) are fixed. Until the rule is frozen, a result of "invalid" can mean the
  threshold is wrong, not the recording.
- "Any one signal" is a low bar on purpose. It rejects a scenario that has no visible effect, and does not claim
  the effect is easy to find.
