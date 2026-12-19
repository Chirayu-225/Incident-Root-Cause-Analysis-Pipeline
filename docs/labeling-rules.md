# Labeling rules

Write these down before any recording. Change them only with a decision record.

## What counts as correct

- **Cause:** the report's `root_cause_category` is in the scenario's `accepted_categories`.
- **Component:** one of `accepted_components` appears in the report's `component` text.
- Both lists live in `faults/catalog.yaml`.

## Overlapping faults

| Fault | Often looks like | Rule |
|---|---|---|
| slow_db_query | db_pool_exhausted (slow queries hold connections) | Only `slow_db_query` counts. The pool fills as a side effect. |
| network_latency | slow_db_query (everything is slow) | The delay sits between api-service and order-service; postgres p95 stays flat. |
| dependency_failure | cache_stampede (cache misses) | Redis errors mean `dependency_failure`. Misses without errors mean `cache_stampede`. |
| bad_config_deploy | bad_code_deploy | `kind: config` in the ledger means config; `kind: image` means code. |

## Noise rules

- Noise must never cause the same symptoms as the fault in the same scenario.
- Noise deploys go to api-service only. Faults with deploys go to order-service. The one exception is
  `bad_config_deploy` on api-service (a wrong `ORDER_URL`): that scenario never uses noise 0, so the only
  deploy on api-service is the real one.

## Variations

Each fault has 5 variations (v1-v2 tune, v3-v5 holdout). 5 faults have an extra tune-only calibration scenario, v6, at
strength 0.4. It was added so the validity thresholds are measured at the weakest strength, and it is never used in the
holdout. That makes 55 scenarios: 25 tune and 30 holdout. A variation sets three axes, listed in
`eval/scenarios.yaml` as `variation_axes` (what differs from v1):

- **service:** the service the fault hits, where the demo system allows more than one.
- **strength:** 0.4, 0.7 or 1.0 of the full failure level. `faults/catalog.yaml` says what it means for each fault.
- **traffic:** low, normal or high load (12, 20 or 35 requests per second).

Every variation from v2 to v5 differs from v1 in at least two axes (v6 only in strength). `bad_config_deploy` has no
strength, so two of its variations differ in one axis. No tune scenario has the same (fault, service, strength, traffic) as a holdout
one. The truth labels (accepted categories and components) follow the target service. Both are checked by
`tests/test_scenarios.py`.

## Time rules

- `alert_ts` is when the fault has been active for `fault_s` seconds.
- No data after `alert_ts` is stored or returned.
- Every scenario starts from a clean stack (`down -v`).

## Leak rules

- Logs, span names, deploy details and the alert text never contain fault names or test words.
- `python -m rca.leakcheck snapshots` must pass before any eval run.
