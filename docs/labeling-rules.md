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
- Noise deploys go to api-service only. Faults with deploys go to order-service.

## Time rules

- `alert_ts` is when the fault has been active for `fault_s` seconds.
- No data after `alert_ts` is stored or returned.
- Every scenario starts from a clean stack (`down -v`).

## Leak rules

- Logs, span names, deploy details and the alert text never contain fault names or test words.
- `python -m rca.leakcheck snapshots` must pass before any eval run.
