from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from rca.backends.base import TelemetryBackend


class SnapshotBackend(TelemetryBackend):
    """Reads a recorded scenario from SQLite. Read-only. Never reads the truth table."""

    def __init__(self, path: str | Path, **kw):
        super().__init__(**kw)
        self.path = Path(path)
        self.conn = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True)
        self.conn.row_factory = sqlite3.Row
        self.meta = {r["key"]: json.loads(r["value"])
                     for r in self.conn.execute("SELECT key, value FROM meta")}
        self.cutoff_ts = int(self.meta["data_cutoff_ts"])

    def alert(self) -> dict:
        return {"ts": int(self.meta["alert_ts"]), "text": self.meta["alert_text"],
                "window_start": int(self.meta["window_start"])}

    def _metrics(self, service, metric, s, e):
        cur = self.conn.execute(
            "SELECT ts, value FROM metrics WHERE service = ? AND metric = ? AND ts BETWEEN ? AND ? ORDER BY ts",
            (service, metric, s, e))
        return [(r["ts"], r["value"]) for r in cur]

    def _logs(self, service, levels, substring, s, e):
        marks = ",".join("?" * len(levels))
        cur = self.conn.execute(
            f"SELECT ts, service, severity, message, trace_id FROM logs "
            f"WHERE ts BETWEEN ? AND ? AND (? = 'any' OR service = ?) AND severity IN ({marks}) "
            f"AND instr(lower(message), lower(?)) > 0",
            (s, e, service, service, *levels, substring))
        return [dict(r) for r in cur]

    def _find_traces(self, service, min_duration_ms, status, s, e):
        cur = self.conn.execute(
            "SELECT trace_id, name, duration_ms, status, start_ts FROM spans "
            "WHERE service = ? AND duration_ms >= ? AND start_ts BETWEEN ? AND ? AND (? = 'any' OR status = ?)",
            (service, min_duration_ms, s, e, status, status))
        best: dict[str, dict] = {}
        for r in cur:  # one row per trace: its slowest matching span
            if r["trace_id"] not in best or r["duration_ms"] > best[r["trace_id"]]["duration_ms"]:
                best[r["trace_id"]] = {"trace_id": r["trace_id"], "span_name": r["name"],
                                       "duration_ms": r["duration_ms"], "status": r["status"],
                                       "start_ts": r["start_ts"]}
        return list(best.values())

    def _trace_spans(self, trace_id):
        cur = self.conn.execute(
            "SELECT trace_id, span_id, parent_id, service, name, start_ts, duration_ms, status "
            "FROM spans WHERE trace_id = ?", (trace_id,))
        return [dict(r) for r in cur]

    def _deploys(self, s, e):
        cur = self.conn.execute("SELECT ts, service, kind, detail FROM deploys WHERE ts BETWEEN ? AND ?", (s, e))
        return [dict(r) for r in cur]

    def _service_map(self):
        return [(r["caller"], r["callee"]) for r in self.conn.execute("SELECT caller, callee FROM service_map")]
