# Incident Root-Cause Analysis Pipeline

A test bench for AI agents that find the cause of software outages, with numbers that show whether they work.

## The problem

When a service breaks, most of the recovery time goes into finding the cause. AI agents claim to help. This project measures if they do.

## How it works

```
Phase 1: make test cases (needs Docker)
  Demo system --> Fault injector --> Telemetry --> Snapshot file (+ real cause, hidden)

Phase 2: test the AI (no Docker, runs on saved files)
  Snapshot file --> AI agent (read-only tools) --> Report --> Score vs the real cause
```

- The scope is Plan B: 6 faults, 17 tune snapshots and 12 holdout snapshots.
  - The 6 faults are `slow_db_query`, `memory_leak`, `queue_backlog`, `network_latency`, `bad_config_deploy` and
    `bad_code_deploy`.
  - Tune: variations v1, v2 and v6 (`bad_config_deploy` has v1 and v2 only). Prompts were tuned on these.
  - Holdout: variations v3 and v4, two per fault. They are used once, for the final score.
  - v5 is not used. It is kept for a later agent version.
  - 4 other faults (`db_pool_exhausted`, `dependency_failure`, `cache_stampede`, `cpu_saturation`) are "not covered":
    they have no tune recordings and no frozen validity rule, so they are not scored.
  - `eval/scenarios.yaml` still lists all 55 scenario definitions. Plan B records 29 of them.
- Variations differ in target service, fault strength and traffic level (see `docs/labeling-rules.md`).
- Three methods are compared: fixed rules, an LLM without tools, and the agent with tools.
- Evidence in each report is checked by code, not by reading it.
- Prompt injection through log lines is planned (roadmap step 6). It is not part of the numbers below.

## Model

The main model is `gemini-3.5-flash-lite` (Gemini API, free tier), at temperature 0. It is used for tuning and for the
holdout, and there is no fallback. Groq (`openai/gpt-oss-120b`) is kept as a reserve only. The reasons are in
`docs/decisions/0004-main-model-gemini-3.5-flash-lite.md`. Every result records the model that was configured and the
model that answered.

## Results

12 holdout scenarios. Fixed rules ran once per scenario, the two LLM methods 3 times.

| Method | Cause correct (Wilson 95%) | Component correct (Wilson 95%) |
|---|---|---|
| Fixed rules | 12/12, 100% (76% to 100%) | 10/12, 83% (55% to 95%) |
| LLM without tools | 20/36, 56% (40% to 70%) | 23/36, 64% (48% to 78%) |
| Agent with tools | 29/36, 81% (65% to 90%) | 26/36, 72% (56% to 84%) |

The intervals of the LLM methods are approximate, because the 3 runs of one scenario are not independent.

- **Fixed rules beat the agent**, on cause (12/12 against 29/36) and on component (10/12 against 26/36).
- **The agent's lead over the LLM without tools is not statistically significant** with 12 scenarios: better on 5,
  worse on 2, equal on 5 (two-sided sign test, p = 0.45).
- **`network_latency` shows the largest gap between the LLM methods:** the agent had the cause right in 5 of 6 runs,
  the LLM without tools in 0 of 6.
- **6 of the 36 agent runs ended with invalid output** before their first tool call. They are scored as wrong.
- **On `slow_db_query` the agent often named the wrong component:** 1 of 6 runs named `postgres`.

Full tables, traces and the run record: [docs/results.md](docs/results.md).

To browse the snapshots and results in one HTML page, see [docs/viewer.md](docs/viewer.md).

## Quick start (no Docker needed)

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env               # then add your Gemini key (the Groq key is for the reserve only)

pytest -q                                      # all tests (1 is skipped: it needs Docker)
python -m scripts.make_sample_snapshots        # 4 hand-made snapshots
python -m rca.leakcheck snapshots/samples      # no answer leaks
python -m rca.validity snapshots/samples       # alert fired and fault visible
python -m rca.eval.runner --method rules       # baseline 1
python -m rca.eval.runner --method agent       # the agent (needs a Gemini key)
```

The 4 sample snapshots test the code only. They are synthetic and never count toward the final score.

## How to reproduce

The holdout protocol is in `docs/evaluation-protocol.md`. It was written before the holdout was recorded. The code
state it refers to is the tag `v1-frozen`.

**1. Record the snapshots.** Recording needs Docker and no LLM. It runs in GitHub Actions: workflow
`record-scenarios` (`.github/workflows/record.yml`), started by hand. It has two inputs:

- `ids`: scenario IDs separated by spaces. Each ID is recorded in its own job and takes about 15 minutes.
- `ref`: the branch or tag to record from. Use `v1-frozen`.

The IDs for Plan B:

```
tune:     slow_db_query_v1 slow_db_query_v2 slow_db_query_v6 memory_leak_v1 memory_leak_v2 memory_leak_v6
          queue_backlog_v1 queue_backlog_v2 queue_backlog_v6 network_latency_v1 network_latency_v2 network_latency_v6
          bad_code_deploy_v1 bad_code_deploy_v2 bad_code_deploy_v6 bad_config_deploy_v1 bad_config_deploy_v2
holdout:  slow_db_query_v3 slow_db_query_v4 memory_leak_v3 memory_leak_v4 queue_backlog_v3 queue_backlog_v4
          network_latency_v3 network_latency_v4 bad_config_deploy_v3 bad_config_deploy_v4
          bad_code_deploy_v3 bad_code_deploy_v4
```

Each job checks its own snapshot (leak check, validity check and parity test) and uploads the file as the artifact
`snapshots-<id>`. The artifact is kept for one day. Download the files into `snapshots/recorded/` (tune) and
`snapshots/holdout/` (holdout). Snapshots are never committed. To record on your own machine, see `docs/CODESPACES.md`.

**2. Check the snapshots.**

```bash
python -m rca.leakcheck snapshots/holdout
python -m rca.validity snapshots/holdout
```

**3. Score.** Each command uses its own `--out` folder, because the runner overwrites `<method>.jsonl` in the folder.

```bash
python -m rca.eval.runner --method rules --split holdout --snapshots snapshots/holdout --out results/holdout_rules
python -m rca.eval.runner --method llm_notools --split holdout --snapshots snapshots/holdout --runs 3 --no-fallback --timeout 300 --out results/holdout_notools
python -m rca.eval.runner --method agent --split holdout --snapshots snapshots/holdout --runs 3 --no-fallback --timeout 300 --out results/holdout_agent
```

The free tier allows 500 requests a day. The no-tools and agent runs together need more than that, so they take more
than one day. The client stops cleanly with "daily budget left: N". Run the command again after midnight Pacific time,
with a new `--out` folder (for example `results/holdout_agent_day2`). Replies that are already cached are not asked
again. A `provider_failed` scenario is run again the same way, up to 3 attempts. Give all the folders to step 4.

**4. Read the results.** The runner writes a summary table in each `--out` folder. The per-scenario table (runs correct
out of runs scored, failed attempts, timeouts, model mismatches, invalid scenarios) comes from:

```bash
python -m rca.eval.per_scenario --results results/holdout_rules results/holdout_notools results/holdout_agent
# add every extra --out folder (later days, reruns) to the same list
```

## Repo layout

| Path | Contents |
|---|---|
| `rca/backends/` | `TelemetryBackend` interface, `SnapshotBackend` (SQLite), `LiveBackend` (Prometheus, Loki, Tempo) |
| `rca/agent/` | Tools with call IDs, prompts, report schema, the tool loop |
| `rca/llm/` | Client for Gemini and Groq models: per-model limits, pacing, daily count, disk cache, retries |
| `rca/eval/` | Baselines, evidence checker, scoring, runner, summary and per-scenario tables |
| `rca/leakcheck.py` | Fails if a snapshot contains fault names |
| `rca/validity.py` | The frozen validity rule (version 1, six faults) |
| `demo-system/` | api-service, order-service, worker-service, seed SQL |
| `telemetry/` | OpenTelemetry Collector, Prometheus rules, Loki, Tempo, Grafana |
| `faults/` | Fault catalog and injector |
| `recorder/` | Scenario runner and snapshot exporter |
| `eval/scenarios.yaml` | The 55 scenario definitions and the tune/holdout split. Plan B uses 17 tune and 12 holdout. |
| `docs/` | Design, labeling rules, validity rule, prompt changes, evaluation protocol, decision records, roadmap |

## Stack

Python, FastAPI, Postgres, Redis, Docker Compose, k6, Toxiproxy, OpenTelemetry, Prometheus, Loki, Tempo, Grafana, SQLite, Pydantic, Gemini free tier (Groq as a reserve), pytest, GitHub Actions. All free.

## Limits

- **LLM noise.** On the same prompt, 4 of 8 tune scenarios gave a different cause in a second run. One run per scenario
  cannot show a change of one scenario. The holdout uses 3 runs per scenario.
- **A misleading deploy event.** 16 of the 17 tune snapshots contain an unrelated `api-service` image event (planned
  noise). It sometimes misleads the agent, mostly when the agent does not compare the event time with the symptom start.
- **`network_latency` is wrong in a stable way.** `network_latency_v1` and `network_latency_v6` were wrong in every
  round and in both runs of the final prompt.
- **Rule 3a shows no sign of use.** No thought of the agent quotes it (0 of 323 thoughts checked).
- **Trace sample.** A snapshot keeps 1 in 10 traces (chosen by trace ID) plus every error trace.
- **Recordings differ.** The same fault gives different data in each recording.
- **The load is small.** The demo system has three app services and 12 to 35 requests per second. Real systems have more
  services and more noise.
- **Free-tier limits and outages.** Daily and per-minute limits slow big runs. A provider can fail: Gemma 4 31B failed
  20 of 22 requests in a trial. A run that fails on a provider error is `provider_failed`, is run again, and is not
  scored as wrong.
- **Tune scenarios pass the validity rule by construction.** The thresholds were calibrated on the same 17 tune
  snapshots (`docs/validity-rule.md`). Only the holdout shows whether the rule holds on new recordings.
- **Models change.** Free LLM models change over time. Every score names the model that made it.
- **Only valid scenarios count.** A recorded scenario counts only if its alert fired and the fault is visible in at
  least one signal. Invalid scenarios are not scored. The report lists each one with its reason and gives the count.
- **The holdout differs from tune** in fault strength and traffic level (and in the target service for some faults),
  so a good tune score does not guarantee the same score on the holdout. The 12 holdout scenarios also give wide
  confidence intervals. The tables show them.
