# Evaluation protocol (holdout)

Written on 2026-12-20, before the holdout is recorded and before any agent has run on a holdout scenario. The repository
state when this was written is `f677d3a` plus this commit. After the first holdout result, nothing in this protocol
changes (see "Freeze").

## Scenarios

12 holdout scenarios: the six faults that the frozen validity rule covers (version 1), with variations v3 and v4.

| Fault | Scenarios |
|---|---|
| slow_db_query | `slow_db_query_v3`, `slow_db_query_v4` |
| memory_leak | `memory_leak_v3`, `memory_leak_v4` |
| queue_backlog | `queue_backlog_v3`, `queue_backlog_v4` |
| network_latency | `network_latency_v3`, `network_latency_v4` |
| bad_config_deploy | `bad_config_deploy_v3`, `bad_config_deploy_v4` |
| bad_code_deploy | `bad_code_deploy_v3`, `bad_code_deploy_v4` |

- **v5 stays unused.** The six v5 scenarios are reserved for a later agent version. They are not run in this evaluation.
- The four faults the validity rule does not cover (db_pool_exhausted, dependency_failure, cache_stampede,
  cpu_saturation) are not part of this evaluation.
- The runner is pointed at a folder that holds only these 12 snapshot files, so `--split holdout` cannot pick up a v5 file.
- The tune split (v1, v2, v6) is not scored here.

## Model and prompt

- Model: `gemini-3.5-flash-lite` (Gemini API), temperature 0, no fallback (`--no-fallback`). One model for tuning and
  holdout (`docs/decisions/0004-main-model-gemini-3.5-flash-lite.md`).
- Agent prompt: the Round 3 prompt, `rca/agent/prompts.py` as of commit `9b8f37a` (`docs/prompt-changes.md`, "Final prompt").
- Scenario time limit 300 s (`--timeout 300`). Waits after a 5xx or a 429 do not count toward it. A scenario that waited more
  than 600 s in total for provider errors ends as `provider_failed`. A 5xx is retried up to 6 attempts.
- Free-tier limits are enforced by the client (15 requests/min, 500/day, 20% margin). If the daily guard stops a command
  ("daily budget left: N"), the evaluation continues after midnight Pacific time. The result files hold all rows.

## Methods

| Method | Runs | Command (`--snapshots` is the folder with the 12 files) |
|---|---|---|
| Rules baseline | once per scenario (no LLM, deterministic) | `python -m rca.eval.runner --method rules --split holdout` |
| No-tools LLM baseline | 3 per scenario | `python -m rca.eval.runner --method llm_notools --split holdout --runs 3 --no-fallback --timeout 300` |
| Agent | 3 per scenario | `python -m rca.eval.runner --method agent --split holdout --runs 3 --no-fallback --timeout 300` |

- The three runs of one scenario use different cache keys (run 0, 1, 2), so they are separate calls to the model.
- Rerunning the same run number replays the replies already cached and continues from where it stopped. It is the same run,
  not a new draw. The cache does not store empty replies; they are asked again.
- **Result folders.** The runner overwrites `<method>.jsonl` at every command. Each command (each day, and each rerun of a
  `provider_failed` scenario) therefore uses its own `--out` folder, and all folders are given to the script. A failed
  attempt stays in its folder and is counted; a scored row of the same method, scenario and run in a later folder is the
  one that is scored.
- Request budget, for planning: the Round 3 agent runs used about 10 requests each, so 36 agent runs need about 360
  requests, plus retries and the no-tools baseline. This does not fit in one day of 500 requests; expect two days.

## Metrics

- **Primary: cause accuracy.** A run is correct if its `root_cause_category` is in the scenario's accepted categories.
- **Secondary: component accuracy.** A run is correct if its component matches an accepted component.
- **Pooled run accuracy** for each method: correct runs divided by scored runs, with a Wilson 95% interval
  (`rca.eval.report.wilson`). The interval is only approximate: the 3 runs of one scenario are not independent, so it is
  narrower than it should be.
- **Per-scenario table:** runs correct out of 3, for cause and for component, for each method (the rules baseline: 0 or 1).
  It is made by `python -m rca.eval.per_scenario --results <folder> [<folder> ...]` from the result files
  (`<folder>/<method>.jsonl`). The same script lists the `provider_failed` attempts, the timeouts and the
  `model_mismatch` rows per scenario, and the invalid and not-covered scenarios apart.
- Also reported, not primary: accuracy by fault type, evidence validity, steps, tokens, seconds and requests per run.

## What is scored and what is not

- **Invalid or not-covered scenarios** (frozen validity rule, version 1) are reported with their counts and reasons and are
  not scored.
- **`provider_failed`** (the API failed: HTTP 5xx, timeouts, 429 after retries, or over 600 s of waiting): the run is run
  again, up to 3 attempts. The number of attempts per scenario is reported. A run that is still `provider_failed` after
  3 attempts is listed and not scored; it is not counted as wrong.
- **Timeout** (the 300 s scenario limit, for any reason other than provider waits) counts as wrong.
- **Invalid-format failure** (two invalid replies in a row) counts as wrong.
- No request caps (`--max-requests`) are used, so no run ends as `budget_stop`.
- **Every result records the model that answered** next to the configured model. Any `model_mismatch` is listed in the report.

## Freeze

Nothing about the agent, the prompts, the validity rule or the scoring changes after the first holdout result. This covers
`rca/agent/`, `faults/catalog.yaml`, `rca/validity.py`, `rca/eval/scoring.py`, `eval/scenarios.yaml` and the model in
`config/settings.yaml`. If something must change, the holdout result before the change is kept, and the change is a new
version of the agent, evaluated on scenarios that were not used before (the v5 scenarios).
