# Design

## Goal

Measure whether an LLM agent can find the root cause of an outage from telemetry, and prove it with numbers.

## Two phases

1. **Record (needs Docker).** Start the demo system, add steady load and noise, inject one known fault, fire an
   alert, and export all telemetry up to the alert into one SQLite file. The real cause is stored in a `truth`
   table that the agent cannot read.
2. **Evaluate (no Docker).** Replay each file through the same tools. Score each report against the truth.

## One interface, two backends

The agent never writes PromQL or LogQL. It calls six tools with fixed parameters:

| Tool | Parameters |
|---|---|
| `query_metrics` | service, metric (fixed list), start, end |
| `search_logs` | service or `any`, minimum severity, substring, start, end |
| `find_traces` | service, min_duration_ms, status, start, end |
| `get_trace` | trace_id |
| `list_deploy_events` | start, end |
| `get_service_map` | none |

`TelemetryBackend` checks inputs, aligns time to the 15 s grid, cuts data at the alert time, and formats output.
`LiveBackend` and `SnapshotBackend` only fetch rows. The parity test checks that both return the same output.

## Metrics

Prometheus recording rules compute about 8 derived metrics with `[1m]` windows. The agent sees only these names.
The exporter saves the computed series, so offline mode needs no `histogram_quantile`.

## Evidence

Each tool call gets an ID (`call_1`, …). A report cites `{call_id, field, op, value}`. The harness looks up the
value itself and checks the predicate. Ops: `gt`, `lt`, `eq`, `contains`, `ratio_gt`.

## Baselines

1. Rules: fixed thresholds, no LLM.
2. LLM without tools: a fixed summary of all metrics, error logs and deploys.
3. Agent: the tool loop (max 12 calls).
4. Agent without the injection defense, for the security result.

## LLM

One model per run, through the OpenAI-compatible API of Groq (default) or Gemini; `--provider` and `--model` choose
it. There is no fallback. Temperature 0. Every reply is cached on disk per
run number: repeating a command is free and reproducible, while `--runs 3` makes three independent runs.

Each model has its free-tier limits in `config/settings.yaml`. The client paces requests 20% under the per-minute
limits and counts requests per Pacific day. A pacing wait counts toward the scenario time limit; a wait after a 5xx or 429 does not. A scenario that waited more
than 600 s in total for provider errors ends as `provider_failed`, never as `timeout`. Each result records
the configured model and the model that answered; if they differ, its status is `model_mismatch`. A run stopped by
`--max-requests` or `--max-requests-total` is a `budget_stop`, and a run that the API failed under `--no-fallback`
is `provider_failed`. Neither is scored; the report lists them separately. Two invalid replies in a row are the
model's own failure, so that run is scored as wrong.
