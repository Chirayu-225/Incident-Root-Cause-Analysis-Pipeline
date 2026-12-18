# 0001: Fixed-parameter tools instead of PromQL and LogQL

**Status:** accepted

**Context.** The agent must work against a live stack and against offline SQLite snapshots. Raw PromQL and LogQL
cannot run on SQLite without a custom query engine. Small models also write invalid queries.

**Decision.** The agent uses six tools with fixed parameters. A shared `TelemetryBackend` does checks, time
alignment and formatting. Two backends fetch rows: live (query templates) and snapshot (SQL).

**Consequences.** Offline evals are fast and free. The agent cannot write ad-hoc queries. A CI parity test must
show that both backends return the same output.
