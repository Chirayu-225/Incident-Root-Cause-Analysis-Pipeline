"""One SQLite file per scenario. The agent never sees the truth table."""

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS metrics (ts INTEGER NOT NULL, service TEXT NOT NULL, metric TEXT NOT NULL, value REAL);
CREATE TABLE IF NOT EXISTS logs (
    ts INTEGER NOT NULL, service TEXT NOT NULL, severity TEXT NOT NULL,
    message TEXT NOT NULL, trace_id TEXT, attrs_json TEXT
);
CREATE TABLE IF NOT EXISTS spans (
    trace_id TEXT NOT NULL, span_id TEXT NOT NULL, parent_id TEXT, service TEXT NOT NULL,
    name TEXT NOT NULL, start_ts REAL NOT NULL, duration_ms REAL NOT NULL, status TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS deploys (ts INTEGER NOT NULL, service TEXT NOT NULL, kind TEXT NOT NULL, detail TEXT);
CREATE TABLE IF NOT EXISTS service_map (caller TEXT NOT NULL, callee TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS truth (
    fault_type TEXT NOT NULL, component TEXT NOT NULL, variation TEXT,
    accepted_categories TEXT NOT NULL, accepted_components TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_metrics ON metrics (service, metric, ts);
CREATE INDEX IF NOT EXISTS ix_logs ON logs (ts, service);
CREATE INDEX IF NOT EXISTS ix_spans ON spans (trace_id);
CREATE INDEX IF NOT EXISTS ix_spans_svc ON spans (service, start_ts);
"""

# Meta keys every snapshot must have.
REQUIRED_META = ("scenario_id", "alert_ts", "alert_text", "window_start", "data_cutoff_ts", "split")
