# Holdout results

12 holdout scenarios (v3 and v4 of six faults), scored as set out in `docs/evaluation-protocol.md`. The rules baseline
ran once per scenario. The no-tools LLM and the agent ran 3 times per scenario.

All 12 scenarios were valid. There were 0 invalid, 0 not covered, 0 `provider_failed`, 0 `timeout` and 0
`model_mismatch` rows. No run was repeated.

## Totals

| Method | Cause correct | Wilson 95% | Component correct | Wilson 95% |
|---|---|---|---|---|
| Fixed rules | 12/12 (100%) | 76% to 100% | 10/12 (83%) | 55% to 95% |
| LLM without tools | 20/36 (56%) | 40% to 70% | 23/36 (64%) | 48% to 78% |
| Agent with tools | 29/36 (81%) | 65% to 90% | 26/36 (72%) | 56% to 84% |

The intervals for the two LLM methods are only approximate. The 3 runs of one scenario are not independent, so the
real intervals are wider.

## Per scenario

Runs correct out of runs scored.

| Scenario | Rules cause | Rules component | No-tools cause | No-tools component | Agent cause | Agent component |
|---|---|---|---|---|---|---|
| `bad_code_deploy_v3` | 1/1 | 1/1 | 3/3 | 3/3 | 3/3 | 3/3 |
| `bad_code_deploy_v4` | 1/1 | 1/1 | 3/3 | 3/3 | 2/3 | 2/3 |
| `bad_config_deploy_v3` | 1/1 | 1/1 | 3/3 | 3/3 | 3/3 | 3/3 |
| `bad_config_deploy_v4` | 1/1 | 1/1 | 0/3 | 1/3 | 3/3 | 3/3 |
| `memory_leak_v3` | 1/1 | 1/1 | 1/3 | 3/3 | 2/3 | 2/3 |
| `memory_leak_v4` | 1/1 | 1/1 | 3/3 | 3/3 | 3/3 | 3/3 |
| `network_latency_v3` | 1/1 | 0/1 | 0/3 | 0/3 | 2/3 | 2/3 |
| `network_latency_v4` | 1/1 | 0/1 | 0/3 | 0/3 | 3/3 | 3/3 |
| `queue_backlog_v3` | 1/1 | 1/1 | 2/3 | 2/3 | 2/3 | 2/3 |
| `queue_backlog_v4` | 1/1 | 1/1 | 3/3 | 3/3 | 2/3 | 2/3 |
| `slow_db_query_v3` | 1/1 | 1/1 | 0/3 | 0/3 | 2/3 | 1/3 |
| `slow_db_query_v4` | 1/1 | 1/1 | 2/3 | 2/3 | 2/3 | 0/3 |
| **All runs** | **12/12** | **10/12** | **20/36** | **23/36** | **29/36** | **26/36** |

## Agent against the LLM without tools

Each scenario is compared on the number of runs with the right cause.

| Agent is | Scenarios | Which |
|---|---|---|
| better | 5 | `bad_config_deploy_v4`, `memory_leak_v3`, `network_latency_v3`, `network_latency_v4`, `slow_db_query_v3` |
| worse | 2 | `bad_code_deploy_v4`, `queue_backlog_v4` |
| equal | 5 | `bad_code_deploy_v3`, `bad_config_deploy_v3`, `memory_leak_v4`, `queue_backlog_v3`, `slow_db_query_v4` |

Two-sided sign test on the 7 scenarios that differ (5 better, 2 worse): **p = 0.45**. The difference is not
statistically significant.

## The six agent rows with "invalid output twice"

They are scored as wrong, as the protocol says for an invalid-format failure. Each made **0 tool calls**: the first two
requests both got HTTP 200 and an empty reply, and the run ended.

| Scenario | Run | `finish_reason`, request 1 | `finish_reason`, request 2 |
|---|---|---|---|
| `bad_code_deploy_v4` | 1 | `MALFORMED_FUNCTION_CALL` | `MALFORMED_FUNCTION_CALL` |
| `memory_leak_v3` | 0 | `MALFORMED_FUNCTION_CALL` | `tool_calls` |
| `network_latency_v3` | 2 | `MALFORMED_FUNCTION_CALL` | `MALFORMED_FUNCTION_CALL` |
| `queue_backlog_v3` | 2 | `MALFORMED_FUNCTION_CALL` | `MALFORMED_FUNCTION_CALL` |
| `queue_backlog_v4` | 0 | `MALFORMED_FUNCTION_CALL` | `MALFORMED_FUNCTION_CALL` |
| `slow_db_query_v4` | 1 | `MALFORMED_FUNCTION_CALL` | `MALFORMED_FUNCTION_CALL` |

The API writes the value as `function_call_filter: MALFORMED_FUNCTION_CALL`.

**Counted after the test, not the score:** of the 30 agent runs that gave a report, 29 had the right cause.

## Wrong components on `slow_db_query`

The accepted component is `postgres`. The agent's six runs:

| Scenario | Run | Cause named | Component named | Cause | Component |
|---|---|---|---|---|---|
| `slow_db_query_v3` | 0 | `slow_db_query` | `postgres` | right | right |
| `slow_db_query_v3` | 1 | `slow_db_query` | `order-service` | right | wrong |
| `slow_db_query_v3` | 2 | `bad_code_deploy` | `api-service` | wrong | wrong |
| `slow_db_query_v4` | 0 | `slow_db_query` | `order-service` | right | wrong |
| `slow_db_query_v4` | 1 | none (invalid output) | none | wrong | wrong |
| `slow_db_query_v4` | 2 | `slow_db_query` | `order-service` | right | wrong |

What the traces show:

- **The three `order-service` runs** each opened a slow trace in which almost all the time is in a `SELECT` span of
  `order-service` (59 of 61 ms in v3, 48 of 50 ms in v4). Each cited that span as evidence and suggested improving the
  query "in order-service" (v3 run 1, v4 run 0 and v4 run 2).
- **None of the three asked for `postgres` `p95_latency_ms`.** They asked for other `postgres` metrics (`cpu_usage`, and
  in two runs `db_pool_in_use`). The run that named `postgres` (v3 run 0) did ask for it and cited it.
- **One thought** (v3 run 1) says that `order-service` "spends almost all its time in SELECT (postgres)". The final
  report still names `order-service`.
- **The `api-service` run** (v3 run 2) opened no trace. It cited the latency of `api-service` and the unrelated
  `api-service` image event, and suggested a rollback to 1.4.2. No thought compares the event time with the time the
  symptom started.

## Run record

| Item | Value |
|---|---|
| Frozen code | tag `v1-frozen` (commit `21fc8aa`) |
| Commit at run time | rules: `21fc8aa`; no-tools and agent: `21fe44a` (no change under `rca/`, `faults/`, `config/` or `eval/` since the tag) |
| Model | `gemini-3.5-flash-lite`, temperature 0, no fallback; it answered every LLM request that got an answer |
| Dates | rules: 2026-12-20 (IST); no-tools and agent: 2026-12-23 (IST), which is 2026-12-22 Pacific time |
| Requests | no-tools: 39; agent: 294; rules: 0. Total 333 of the 500 a day |
| Agent requests with `MALFORMED_FUNCTION_CALL` | 128 of 294; 35 of those replies were empty |
| Result folders (not committed) | `results/holdout_rules`, `results/holdout_notools`, `results/holdout_agent` |

The per-scenario counts come from `python -m rca.eval.per_scenario`. The trace facts come from
`results/holdout_agent/traces/agent/`.
