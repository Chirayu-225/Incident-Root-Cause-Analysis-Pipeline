# Roadmap

Steps 1–3 need no Docker. Their first version is done in this scaffold.

The scope is Plan B: 6 faults, 17 tune snapshots (v1, v2, v6) and 12 holdout snapshots (v3, v4). The v5 scenarios are
not used; they are kept for a later agent version. The 4 other faults are extension A: they stay in the catalog and
are "not covered" by the frozen validity rule (version 1). See `docs/evaluation-protocol.md` and
`docs/validity-rule.md`.

| Step | Docker? | Task | Done when |
|---|---|---|---|
| 1 | No | Snapshot schema, `SnapshotBackend`, six tools | Tests pass (done) |
| 2 | No | Report schema, evidence checker, `LLMClient` with cache and fallback | Tests pass (done) |
| 3 | No | Eval runner, three baselines on sample snapshots | Agent runs on samples with a real API key |
| 4 | Yes | Demo system, telemetry stack, fault injector, recorder | One trace links to its logs in Grafana; `rca:*` metrics show in Prometheus |
| 5 | Yes | Record the Plan B scenarios (17 tune, 12 holdout), parity test | `tests/test_parity.py` passes; leak check passes |
| 6 | No | Real evals on the 12 holdout scenarios, injection tests, ablations, write-up | README has the score table |

## Extension A

Record and score the 4 faults that are not covered (`db_pool_exhausted`, `dependency_failure`, `cache_stampede`,
`cpu_saturation`). This needs a validity rule for them first. It is not part of Plan B.

## Ablations (step 6)

Remove one tool at a time from `TOOL_SPECS` and rerun the agent on the holdout split.
Report the drop in cause accuracy per tool.
