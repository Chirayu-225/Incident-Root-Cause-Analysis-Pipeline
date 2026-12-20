# Prompt changes

One section per round. A round is one run of the agent on all 17 tune snapshots with the prompt as it is at that
time. The holdout is never used here.

## Round 0 (baseline)

- **Date:** 2026-12-20
- **Model:** gemini-3.5-flash-lite (`gemini`, no fallback), temperature 0
- **Git hash:** 99b437c (prompt, tools and validity rule as frozen; no prompt change yet)
- **Command:** `python -m rca.eval.runner --method agent --split tune --snapshots snapshots/recorded --timeout 300 --no-fallback --out results/round0`
- **Scenarios:** 17 tune snapshots, 1 run each, all valid under the frozen rule
- **Traces:** `results/round0/traces/agent/` (not in git)

| Scenario | Truth | Final answer | Correct | Requests | Seconds | Status |
|---|---|---|---|---|---|---|
| bad_code_deploy_v1 | bad_code_deploy | bad_code_deploy | yes | 1 of 6 (rest from cache) | 2.12 | ok |
| bad_code_deploy_v2 | bad_code_deploy | bad_code_deploy | yes | 5 | 11.65 | ok |
| bad_code_deploy_v6 | bad_code_deploy | bad_code_deploy | yes | 5 | 12.84 | ok |
| bad_config_deploy_v1 | bad_config_deploy | slow_db_query | no | 6 | 44.25 | ok |
| bad_config_deploy_v2 | bad_config_deploy | bad_config_deploy | yes | 5 | 11.9 | ok |
| memory_leak_v1 | memory_leak | memory_leak | yes | 0 of 8 (rest from cache) | 0.05 | ok |
| memory_leak_v2 | memory_leak | bad_code_deploy | no | 10 | 54.94 | ok |
| memory_leak_v6 | memory_leak | memory_leak | yes | 9 | 52.93 | ok |
| network_latency_v1 | network_latency | bad_code_deploy | no | 0 of 8 (rest from cache) | 0.05 | ok |
| network_latency_v2 | network_latency | bad_code_deploy | no | 14 | 64.03 | ok |
| network_latency_v6 | network_latency | bad_code_deploy | no | 13 | 63.52 | ok |
| queue_backlog_v1 | queue_backlog | queue_backlog | yes | 15 | 69.08 | ok |
| queue_backlog_v2 | queue_backlog | none | no | 11 | 58.19 | error |
| queue_backlog_v6 | queue_backlog | queue_backlog | yes | 14 | 64.99 | ok |
| slow_db_query_v1 | slow_db_query | slow_db_query | yes | 14 | 91.09 | ok |
| slow_db_query_v2 | slow_db_query | bad_code_deploy | no | 9 | 26.6 | ok |
| slow_db_query_v6 | slow_db_query | slow_db_query | yes | 11 | 57.2 | ok |

Cause accuracy: 10 of 17 correct (59%, 95% interval 36% to 78%). New requests sent: 142. No provider errors
(every request returned HTTP 200). `queue_backlog_v2` ended `error` because the model gave two invalid replies in a
row; it is scored as wrong.

Three rows (`bad_code_deploy_v1`, `memory_leak_v1`, `network_latency_v1`) were already run in the 2026-12-20 trial
with the same model, prompt and temperature, so the disk cache replayed their replies: their requests and seconds
above are the replay, not a new call. Their answers are the trial's answers.
