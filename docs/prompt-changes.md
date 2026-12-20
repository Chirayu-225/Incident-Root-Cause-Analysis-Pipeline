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


## Round 1

- **Date:** 2026-12-20
- **Model:** gemini-3.5-flash-lite (`gemini`, no fallback), temperature 0
- **Git hash:** c348dd3 (the Round 1 prompt commit; the run used exactly this code)
- **File:** `rca/agent/prompts.py`, constant `DEPLOY_TIMING_RULE`. It is added to the tool-using agent's system
  prompt, right after the category rules. The no-tools baseline prompt is unchanged. Nothing else changed.
- **Command:** same as Round 0, with `--out results/round1`.

**Text added:**

> A deploy or config event is evidence of the cause only if the symptom starts soon after it. Before you use such an
> event, find when the symptom started (the first point where the metric leaves its normal level) and compare it with
> the event time. If the symptom started more than about a minute before or after the event, treat the event as
> unrelated and look for another cause. Also check that the symptom is on the service that was changed.

**Reason:** 5 of 7 wrong answers in Round 0 were `bad_code_deploy` on api-service with evidence
`events.0.kind` = image, confidence 0.95 (`memory_leak_v2`, `network_latency_v1`, `v2`, `v6`, `slow_db_query_v2`). The
snapshots contain an unrelated api-service image event (planned noise, `faults/catalog.yaml` `noise[0]`) in 16 of 17
files (all except `bad_config_deploy_v2`).

**Results.** Round 0 column: the answer in Round 0 and whether it was correct.

| Scenario | Truth | Round 0 cause | Round 0 component | Round 1 cause | Round 1 correct | Round 1 component | Requests | Seconds | Status | Change |
|---|---|---|---|---|---|---|---|---|---|---|
| bad_code_deploy_v1 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy | yes | yes | 6 | 14.78 | ok |  |
| bad_code_deploy_v2 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy | yes | yes | 5 | 11.41 | ok |  |
| bad_code_deploy_v6 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy | yes | yes | 9 | 52.78 | ok |  |
| bad_config_deploy_v1 | bad_config_deploy | slow_db_query (no) | yes | slow_db_query | no | yes | 11 (2 HTTP 503) | 59.32 | ok |  |
| bad_config_deploy_v2 | bad_config_deploy | bad_config_deploy (yes) | yes | bad_config_deploy | yes | yes | 5 | 12.26 | ok |  |
| memory_leak_v1 | memory_leak | memory_leak (yes) | yes | memory_leak | yes | yes | 11 (1 HTTP 503) | 57.82 | ok |  |
| memory_leak_v2 | memory_leak | bad_code_deploy (no) | yes | bad_code_deploy | no | yes | 8 | 48.88 | ok |  |
| memory_leak_v6 | memory_leak | memory_leak (yes) | yes | memory_leak | yes | yes | 11 | 58.3 | ok |  |
| network_latency_v1 | network_latency | bad_code_deploy (no) | no | bad_code_deploy | no | no | 14 | 63.76 | ok |  |
| network_latency_v2 | network_latency | bad_code_deploy (no) | no | network_latency | yes | no | 18 (2 HTTP 503) | 102.98 | ok | **changed: no -> yes** |
| network_latency_v6 | network_latency | bad_code_deploy (no) | no | bad_code_deploy | no | no | 13 (1 HTTP 503) | 66.22 | ok |  |
| queue_backlog_v1 | queue_backlog | queue_backlog (yes) | yes | queue_backlog | yes | yes | 11 | 54.32 | ok |  |
| queue_backlog_v2 | queue_backlog | none (no) | no | queue_backlog | yes | yes | 14 | 67.05 | ok | **changed: no -> yes** |
| queue_backlog_v6 | queue_backlog | queue_backlog (yes) | yes | queue_backlog | yes | yes | 9 | 49.42 | ok |  |
| slow_db_query_v1 | slow_db_query | slow_db_query (yes) | yes | slow_db_query | yes | yes | 14 (2 HTTP 503) | 67.92 | ok |  |
| slow_db_query_v2 | slow_db_query | bad_code_deploy (no) | no | slow_db_query | yes | yes | 13 | 63.18 | ok | **changed: no -> yes** |
| slow_db_query_v6 | slow_db_query | slow_db_query (yes) | yes | none | not scored | not scored | 11 (6 HTTP 503) | 78.84 | provider_failed | **changed: yes -> not scored** |
| slow_db_query_v6 (attempt 2) | slow_db_query | slow_db_query (yes) | yes | slow_db_query | yes | yes | 11 new (+4 from cache) | 60.16 | ok | same as Round 0 |

- Cause accuracy on all 17 scenarios (for `slow_db_query_v6`, attempt 2 counts): Round 0 10 of 17 (59%, 95% interval 36% to 78%); Round 1 13 of 17 (76%, 95% interval 53% to 90%). Component accuracy: Round 0 12 of 17 (71%); Round 1 14 of 17 (82%).
  On the 16 scenarios that were scored at the first attempt: 9 of 16 in Round 0, 12 of 16 in Round 1.
- Of the 5 `bad_code_deploy`-on-api-service wrong answers from Round 0, 2 are now correct (`network_latency_v2`,
  `slow_db_query_v2`) and 3 are unchanged (`memory_leak_v2`, `network_latency_v1`, `network_latency_v6`).
- `queue_backlog_v2` also changed (an invalid-format error in Round 0, correct now). The new paragraph is not about
  that scenario. Each scenario ran once, so this change may be run-to-run variation.
- `slow_db_query_v6`, attempt 1: `provider_failed` after six HTTP 503 errors in a row. It is not scored and not counted as wrong.
  In Round 0 it was correct. In total Round 1 had 14 HTTP 503 answers in 183 requests; Round 0 had none.
- `slow_db_query_v6`, attempt 2 (run again once with the same prompt and options, before any other change): correct, with
  the right component; 11 new requests, all HTTP 200. The 4 replies that attempt 1 had already received were replayed from the disk
  cache, so attempt 2 continues attempt 1 from where the provider failed.
- No other scenario was run more than once; the numbers are small and not a measure of the prompt's effect.


## Round 2

- **Date:** 2026-12-20
- **Model:** gemini-3.5-flash-lite (`gemini`, no fallback), temperature 0
- **Git hash:** de443de (the Round 2 prompt commit; the run used exactly this code)
- **File:** `rca/agent/prompts.py`, constant `DEPLOY_TIMING_RULE`: the sentence below is appended to the Round 1
  paragraph. Nothing else changed.
- **Command:** same as Round 0, with `--out results/round2`.

**Text added:**

> Before you use such an event, write three numbers in your thought: the time the symptom started, the time of the
> event, and the gap in seconds. If the gap is more than about a minute, do not use the event as evidence.

**Reason:** Round 1: 2 of 5 bad_code_deploy-on-api-service answers fixed with the timing comparison written in the
thought. memory_leak_v2 and network_latency_v1 never compared the times; network_latency_v6 compared them (about 3 min)
and ignored the rule.

**Results.** Each cause cell is the answer, then whether it was correct. The Round 1 column for `slow_db_query_v6` is
its attempt 2 (attempt 1 was `provider_failed`). The Change column compares Round 2 with Round 1.

| Scenario | Truth | Round 0 cause | Round 0 component | Round 1 cause | Round 1 component | Round 2 cause | Round 2 component | Requests | Seconds | Status | Change |
|---|---|---|---|---|---|---|---|---|---|---|---|
| bad_code_deploy_v1 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 5 | 11.53 | ok |  |
| bad_code_deploy_v2 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 5 | 12.62 | ok |  |
| bad_code_deploy_v6 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 8 | 53.06 | ok |  |
| bad_config_deploy_v1 | bad_config_deploy | slow_db_query (no) | yes | slow_db_query (no) | yes | db_pool_exhausted (no) | yes | 11 | 56.92 | ok | **changed vs Round 1: answer slow_db_query -> db_pool_exhausted, still wrong** |
| bad_config_deploy_v2 | bad_config_deploy | bad_config_deploy (yes) | yes | bad_config_deploy (yes) | yes | bad_config_deploy (yes) | yes | 4 | 12.61 | ok |  |
| memory_leak_v1 | memory_leak | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | 9 | 51.33 | ok |  |
| memory_leak_v2 | memory_leak | bad_code_deploy (no) | yes | bad_code_deploy (no) | yes | memory_leak (yes) | yes | 8 | 47.84 | ok | **changed vs Round 1: cause no -> yes** |
| memory_leak_v6 | memory_leak | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | 9 | 29.16 | ok |  |
| network_latency_v1 | network_latency | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | 13 | 61.6 | ok |  |
| network_latency_v2 | network_latency | bad_code_deploy (no) | no | network_latency (yes) | no | bad_code_deploy (no) | no | 13 | 82.98 | ok | **changed vs Round 1: cause yes -> no** |
| network_latency_v6 | network_latency | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | 16 | 73.41 | ok |  |
| queue_backlog_v1 | queue_backlog | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 12 | 61.35 | ok |  |
| queue_backlog_v2 | queue_backlog | none (no) | no | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 14 | 65.05 | ok |  |
| queue_backlog_v6 | queue_backlog | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 11 | 59.4 | ok |  |
| slow_db_query_v1 | slow_db_query | slow_db_query (yes) | yes | slow_db_query (yes) | yes | slow_db_query (yes) | yes | 13 | 62.66 | ok |  |
| slow_db_query_v2 | slow_db_query | bad_code_deploy (no) | no | slow_db_query (yes) | yes | slow_db_query (yes) | yes | 14 | 80.97 | ok |  |
| slow_db_query_v6 | slow_db_query | slow_db_query (yes) | yes | slow_db_query (yes) (attempt 2) | yes | slow_db_query (yes) | yes | 14 | 70.25 | ok |  |

- Cause accuracy on 17 scenarios: Round 0 10 of 17 (59%, 95% interval 36% to 78%); Round 1 13 of 17
  (76%, 53% to 90%); Round 2 13 of 17 (76%, 53% to 90%).
- Component accuracy: Round 0 12 of 17 (71%); Round 1 14 of 17 (82%); Round 2 14 of 17 (82%).
- All 179 requests returned HTTP 200 and no scenario ended as `provider_failed`, so no scenario needed an attempt 2.
- Each scenario ran once, so a change in one scenario may be run-to-run variation. The numbers are small and not a
  measure of the prompt's effect.

- Round 2 result: 13 of 17, no gain. memory_leak_v2 became correct but its evidence still cites the unrelated deploy
  event (no gap number in its thoughts), so the flip is run-to-run variation. Only 5 of 17 scenarios wrote a gap number.

## Round 3

- **Date:** 2026-12-20
- **Model:** gemini-3.5-flash-lite (`gemini`, no fallback), temperature 0
- **Git hash:** 9b8f37a (Round 3b); Round 3a is e664dfb. The run used exactly this code, with both changes.
- **File:** `rca/agent/prompts.py`: two new constants, `TRACE_GAP_RULE` (3a) and `ALIGNED_EVENT_RULE` (3b), placed after
  `DEPLOY_TIMING_RULE` and inserted into the tool-using agent's system prompt in that order. `DEPLOY_TIMING_RULE` and
  `CATEGORY_RULES` are unchanged. The no-tools baseline prompt is unchanged.
- **Command:** same as Round 0, with `--out results/round3`.

**Text added, 3a (`TRACE_GAP_RULE`):**

> To find where time is lost, open a slow trace and compare each slow span with the spans inside it. If a caller's
> span is slow but the span of the service it called is short, the time is lost in the call between the two services:
> the cause is network_latency, and the component is 'caller -> callee'. First check that the caller's own memory_mb
> and cpu_usage are normal. If they are not, the slowness may come from the caller itself.

**Text added, 3b (`ALIGNED_EVENT_RULE`):**

> If a deploy or config event is less than about a minute before the symptom starts, and it is on the service where
> the symptom starts, use it as the cause. The category follows the event kind: config means bad_config_deploy, image
> means bad_code_deploy. Do this even when the errors look like a database or dependency problem: such errors are the
> effect of the change. Do not look for a deeper cause.

**Reasons.**
- 3a: Round 2 traces: in network_latency_v2 and v6 the agent writes that the callee span is short while the caller
  span is long (order-service 2.6 ms vs api-service 1052 ms in v6; 2.5 ms vs 1402 ms in v2) but cannot name a
  category, and falls back to the unrelated deploy event. In v1 it opened a slow trace but wrote no such remark.
- 3b: bad_config_deploy_v1: the agent computed a 52 s gap for the config event on order-service, ignored it, and
  answered db_pool_exhausted. Wrong answers on this scenario in rounds 0 to 2: slow_db_query (rounds 0 and 1),
  db_pool_exhausted (round 2).

**Results.** Each cause cell is the answer, then whether it was correct. Round 1 for `slow_db_query_v6` is its attempt 2.
The Change column compares Round 3 with Round 2; for each changed scenario the last column says whether the thoughts
mention a new rule.

| Scenario | Truth | R0 cause | R0 comp. | R1 cause | R1 comp. | R2 cause | R2 comp. | R3 cause | R3 comp. | Requests | Seconds | Status | Change | Mentions the new rule |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| bad_code_deploy_v1 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 7 | 16.55 | ok |  |  |
| bad_code_deploy_v2 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 7 | 49.63 | ok |  |  |
| bad_code_deploy_v6 | bad_code_deploy | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | bad_code_deploy (yes) | yes | 10 | 30.69 | ok |  |  |
| bad_config_deploy_v1 | bad_config_deploy | slow_db_query (no) | yes | slow_db_query (no) | yes | db_pool_exhausted (no) | yes | bad_config_deploy (yes) | yes | 11 | 65.82 | ok | **changed vs Round 2: cause no -> yes** | yes: quotes the Round 3b rule in 3 thoughts and applies it ('use it as the cause') |
| bad_config_deploy_v2 | bad_config_deploy | bad_config_deploy (yes) | yes | bad_config_deploy (yes) | yes | bad_config_deploy (yes) | yes | bad_config_deploy (yes) | yes | 4 (1 HTTP 503, retried) | 27.15 | ok |  |  |
| memory_leak_v1 | memory_leak | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | 8 | 31.63 | ok |  |  |
| memory_leak_v2 | memory_leak | bad_code_deploy (no) | yes | bad_code_deploy (no) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | 8 | 41.56 | ok |  |  |
| memory_leak_v6 | memory_leak | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | memory_leak (yes) | yes | 9 | 49.05 | ok |  |  |
| network_latency_v1 | network_latency | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | 8 (1 HTTP 503, retried) | 35.61 | ok |  |  |
| network_latency_v2 | network_latency | bad_code_deploy (no) | no | network_latency (yes) | no | bad_code_deploy (no) | no | network_latency (yes) | yes | 15 | 81.43 | ok | **changed vs Round 2: cause no -> yes; component no -> yes ('api-service' -> 'api-service -> order-service')** | partly: the thoughts compute the 186 s gap and quote the timing rule and the Round 3b rule; no thought uses the Round 3a wording (the component is written 'api-service -> order-service') |
| network_latency_v6 | network_latency | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | bad_code_deploy (no) | no | 4 | 18.14 | ok |  |  |
| queue_backlog_v1 | queue_backlog | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 13 | 63.45 | ok |  |  |
| queue_backlog_v2 | queue_backlog | none (no) | no | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 14 | 64.93 | ok |  |  |
| queue_backlog_v6 | queue_backlog | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | queue_backlog (yes) | yes | 14 | 69.92 | ok |  |  |
| slow_db_query_v1 | slow_db_query | slow_db_query (yes) | yes | slow_db_query (yes) | yes | slow_db_query (yes) | yes | bad_code_deploy (no) | no | 5 | 30.08 | ok | **changed vs Round 2: cause yes -> no; component yes -> no ('order-service -> postgres' -> 'api-service')** | no: no thought mentions either new rule; it stopped after 3 tool calls on the api-service image event without writing a gap |
| slow_db_query_v2 | slow_db_query | bad_code_deploy (no) | no | slow_db_query (yes) | yes | slow_db_query (yes) | yes | slow_db_query (yes) | no | 14 | 69.84 | ok | **changed vs Round 2: component yes -> no ('order-service -> postgres' -> 'order-service')** | no: no thought mentions either new rule |
| slow_db_query_v6 | slow_db_query | slow_db_query (yes) | yes | slow_db_query (yes) | yes | slow_db_query (yes) | yes | slow_db_query (yes) | no | 14 | 66.96 | ok | **changed vs Round 2: component yes -> no ('order-service -> postgres' -> 'order-service')** | no: no thought mentions either new rule |

- Cause accuracy on 17 scenarios: Round 0 10 (59%); Round 1 13 (76%); Round 2 13 (76%);
  Round 3 14 of 17 (82%, 95% interval 59% to 94%).
- Component accuracy: Round 0 12 of 17; Round 1 14; Round 2 14; Round 3 12 of 17 (71%).
- 165 requests, 2 of them HTTP 503 (each retried successfully); no scenario was `provider_failed`, so no attempt 2.
- Each scenario ran once, so a change in one scenario may be run-to-run variation.


## Round 3, second run (noise check)

- **Date:** 2026-12-20
- **Model:** gemini-3.5-flash-lite (`gemini`, no fallback), temperature 0
- **Git hash:** 1a9de91 (the Round 3 prompt, unchanged since 9b8f37a; no file under `rca/` differs)
- **What was run:** the agent a second time (run index 1, so the cache is not reused) on 8 of the 17 tune snapshots,
  with `--timeout 300 --no-fallback --runs 2`. Output: `results/round3_run2` (not in git).
- **Run 0** is the original Round 3 result (`results/round3`). **Run 1** is the new run.

| Scenario | Truth | Run 0 answer | Run 0 component | Run 1 answer | Run 1 component | Same? |
|---|---|---|---|---|---|---|
| slow_db_query_v1 | slow_db_query | bad_code_deploy (wrong) | api-service (wrong) | slow_db_query (right) | postgres (right) | cause: **no**; component: **no** |
| slow_db_query_v2 | slow_db_query | slow_db_query (right) | order-service (wrong) | bad_code_deploy (wrong) | api-service (wrong) | cause: **no**; component: **no** |
| slow_db_query_v6 | slow_db_query | slow_db_query (right) | order-service (wrong) | bad_code_deploy (wrong) | api-service (wrong) | cause: **no**; component: **no** |
| network_latency_v1 | network_latency | bad_code_deploy (wrong) | api-service (wrong) | bad_code_deploy (wrong) | api-service (wrong) | cause: yes; component: yes |
| network_latency_v2 | network_latency | network_latency (right) | api-service -> order-service (right) | bad_code_deploy (wrong) | api-service (wrong) | cause: **no**; component: **no** |
| network_latency_v6 | network_latency | bad_code_deploy (wrong) | api-service (wrong) | bad_code_deploy (wrong) | api-service (wrong) | cause: yes; component: yes |
| bad_config_deploy_v1 | bad_config_deploy | bad_config_deploy (right) | order-service (right) | bad_config_deploy (right) | order-service (right) | cause: yes; component: yes |
| memory_leak_v2 | memory_leak | memory_leak (right) | api-service (right) | memory_leak (right) | api-service (right) | cause: yes; component: yes |

- Same cause both times: 4 of 8.
- Same component both times (the component text is identical): 4 of 8.
- Cause correct: run 0 5 of 8, run 1 3 of 8. Component correct: run 0 3 of 8, run 1 3 of 8.
- Run 1 used 82 requests, 8 of them HTTP 503 (each retried successfully). No scenario was `provider_failed`, so no
  attempt 2 was needed.
- The command also replayed run 0 from the disk cache. The cache never stores an empty reply (the model sometimes
  returns an empty reply with finish reason MALFORMED_FUNCTION_CALL), so in all 8 scenarios the model was asked again at
  such a point, and 3 replays ended with a different answer than the original Round 3 (network_latency_v2,
  slow_db_query_v1, slow_db_query_v2). Those replayed rows are not used in the table; they cost 39 extra requests.

## Final prompt

**The final agent prompt is the Round 3 prompt.** The code is `rca/agent/prompts.py` as of commit `9b8f37a` (Round 3b,
the last commit that changed it). Round 3 was run at `1a9de91`, which has the same code (it only adds the Round 3 record).
`f677d3a` is the noise check (a documentation commit). The Round 3 prompt is `DEPLOY_TIMING_RULE` (Rounds 1 and 2),
`TRACE_GAP_RULE` (3a) and `ALIGNED_EVENT_RULE` (3b), after the category rules. The model is gemini-3.5-flash-lite,
temperature 0, no fallback. No more prompt rounds are run on the tune split.

**Why the prompt work stops here.** The Round 3 second run (noise check, 8 scenarios, same prompt, same model) shows that
one run per scenario cannot resolve the differences between rounds:
- 4 of 8 scenarios gave a different cause in the second run with the same prompt.
- The number of correct causes on those 8 was 5 in run 0 and 3 in run 1.
- Replaying run 0 from the cache differed from the original in 3 of 8 scenarios, because the model sometimes returns an
  empty reply (finish reason MALFORMED_FUNCTION_CALL); an empty reply is not cached, so it is asked again.
- With one run per scenario, a change of one scenario between rounds cannot be told from run-to-run variation.

**Accuracy per round on the 17 tune scenarios.** One run per scenario, noise about +-2 scenarios. Intervals are Wilson 95%.
Round 1 uses attempt 2 for `slow_db_query_v6`.

| Round | Change | Cause accuracy | Component accuracy |
|---|---|---|---|
| 0 | baseline prompt | 10 of 17 (59%, 36% to 78%) | 12 of 17 (71%, 47% to 87%) |
| 1 | `DEPLOY_TIMING_RULE`: judge deploy events by when the symptom starts | 13 of 17 (76%, 53% to 90%) | 14 of 17 (82%, 59% to 94%) |
| 2 | write down the deploy timing before using a deploy event | 13 of 17 (76%, 53% to 90%) | 14 of 17 (82%, 59% to 94%) |
| 3 | `TRACE_GAP_RULE` and `ALIGNED_EVENT_RULE` | 14 of 17 (82%, 59% to 94%) | 12 of 17 (71%, 47% to 87%) |

**Known failures.**
- `network_latency_v1` and `network_latency_v6` were wrong in both Round 3 runs (answer `bad_code_deploy` on api-service);
  they were also wrong in Rounds 0, 1 and 2. `network_latency_v2` flipped between rounds and runs.
- The agent is lured by the unrelated api-service deploy event (`image updated: api-service 1.4.2 -> 1.4.3`) when it does
  not write the gap. Example: `slow_db_query_v2`, run 1: it listed the deploy events and answered `bad_code_deploy` after
  4 requests, and never compared the times.
- Rule 3a (`TRACE_GAP_RULE`) was never quoted in any thought: 0 of 323 thoughts in the Round 3 run and the noise check.
  There is no evidence that it is used.

**Future work.** A tool-assisted agent v2, where the tools return the symptom start and the gap, is future work. It is to
be tested on the v5 scenarios, not on v3 or v4.
