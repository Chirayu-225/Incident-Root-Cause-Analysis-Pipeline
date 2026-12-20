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

- 55 scenarios: 10 fault types x 5 variations, plus 5 calibration scenarios. 25 for tuning, 30 held out.
  5 faults have an extra tune-only calibration scenario (v6) at strength 0.4, added so the validity thresholds are
  measured at the weakest strength. It is never used in the holdout.
  Variations differ in target service, fault strength and traffic level (see `docs/labeling-rules.md`).
- Three methods are compared: fixed rules, an LLM without tools, and the agent with tools.
- Evidence in each report is checked by code, not by reading it.
- Prompt injection through log lines is tested, with and without a defense.

## Results

_Not recorded yet. The table from `results/summary_*.md` goes here._

## Quick start (no Docker needed)

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env               # then add your Groq and Gemini keys

pytest -q                                      # all tests (1 is skipped: it needs Docker)
python -m scripts.make_sample_snapshots        # 4 hand-made snapshots
python -m rca.leakcheck snapshots/samples      # no answer leaks
python -m rca.validity snapshots/samples       # alert fired and fault visible
python -m rca.eval.runner --method rules       # baseline 1
python -m rca.eval.runner --method agent       # the agent (needs an API key)
```

The 4 sample snapshots test the code only. They are synthetic and never count toward the final score.

## Repo layout

| Path | Contents |
|---|---|
| `rca/backends/` | `TelemetryBackend` interface, `SnapshotBackend` (SQLite), `LiveBackend` (Prometheus, Loki, Tempo) |
| `rca/agent/` | Tools with call IDs, prompts, report schema, the tool loop |
| `rca/llm/` | Client for Groq and Gemini models: pacing, daily count, disk cache, retries |
| `rca/eval/` | Baselines, evidence checker, scoring, runner, summary tables |
| `rca/leakcheck.py` | Fails if a snapshot contains fault names |
| `demo-system/` | api-service, order-service, worker-service, seed SQL |
| `telemetry/` | OpenTelemetry Collector, Prometheus rules, Loki, Tempo, Grafana |
| `faults/` | Fault catalog and injector |
| `recorder/` | Scenario runner and snapshot exporter |
| `eval/scenarios.yaml` | The 55 scenarios and the tune/holdout split |
| `docs/` | Design, labeling rules, decision records, roadmap |

## Stack

Python, FastAPI, Postgres, Redis, Docker Compose, k6, Toxiproxy, OpenTelemetry, Prometheus, Loki, Tempo, Grafana, SQLite, Pydantic, Groq and Gemini free tiers, pytest, GitHub Actions. All free.

## Limits

- The demo system is small. Real systems have more services and more noise.
- 55 scenarios give wide confidence intervals. The tables show them.
- Free LLM models change over time. Every score names the model that made it.
- A recorded scenario counts only if it is valid: its alert fired and the fault is visible in at least one
  signal (`docs/validity-rule.md`). Invalid scenarios are not scored. The report lists each one with the
  reason and gives the count, so the number of scored scenarios can be below 55.
- The validity rule is frozen for 6 of the 10 faults, which is 18 of the 30 holdout scenarios. The other 4 faults have no
  tune recordings yet. Their scenarios are reported as "not covered" and are not scored.
- The holdout differs from tune in fault strength and traffic level (and in the target service for some
  faults), so a good tune score does not guarantee the same score on the holdout.
