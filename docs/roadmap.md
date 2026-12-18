# Roadmap

Steps 1–3 need no Docker. Their first version is done in this scaffold.

| Step | Docker? | Task | Done when |
|---|---|---|---|
| 1 | No | Snapshot schema, `SnapshotBackend`, six tools | Tests pass (done) |
| 2 | No | Report schema, evidence checker, `LLMClient` with cache and fallback | Tests pass (done) |
| 3 | No | Eval runner, three baselines on sample snapshots | Agent runs on samples with a real API key |
| 4 | Yes | Demo system, telemetry stack, fault injector, recorder | One trace links to its logs in Grafana; `rca:*` metrics show in Prometheus |
| 5 | Yes | Record 50 scenarios, parity test | `tests/test_parity.py` passes; leak check passes |
| 6 | No | Real evals, injection tests, ablations, write-up | README has the score table |

## Cut line

If the schedule slips, record only the 6 priority faults in `eval/scenarios.yaml` (30 scenarios).
Drop the prompt-injection work last.

## Ablations (step 6)

Remove one tool at a time from `TOOL_SPECS` and rerun the agent on the holdout split.
Report the drop in cause accuracy per tool.
