from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from rca.snapshot.schema import DDL, REQUIRED_META


class SnapshotWriter:
    """Writes one scenario snapshot. Overwrites an existing file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        self.conn = sqlite3.connect(self.path)
        self.conn.executescript(DDL)

    def set_meta(self, **kv) -> None:
        self.conn.executemany(
            "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
            [(k, json.dumps(v)) for k, v in kv.items()],
        )

    def add_metrics(self, rows) -> None:  # (ts, service, metric, value)
        self.conn.executemany("INSERT INTO metrics VALUES (?, ?, ?, ?)", rows)

    def add_logs(self, rows) -> None:  # (ts, service, severity, message, trace_id, attrs_json)
        self.conn.executemany("INSERT INTO logs VALUES (?, ?, ?, ?, ?, ?)", rows)

    def add_spans(self, rows) -> None:  # (trace_id, span_id, parent_id, service, name, start_ts, duration_ms, status)
        self.conn.executemany("INSERT INTO spans VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)

    def add_deploys(self, rows) -> None:  # (ts, service, kind, detail)
        self.conn.executemany("INSERT INTO deploys VALUES (?, ?, ?, ?)", rows)

    def add_service_map(self, edges) -> None:
        self.conn.executemany("INSERT INTO service_map VALUES (?, ?)", edges)

    def set_truth(self, fault_type, component, variation, accepted_categories, accepted_components) -> None:
        self.conn.execute(
            "INSERT INTO truth VALUES (?, ?, ?, ?, ?)",
            (fault_type, component, variation, json.dumps(accepted_categories), json.dumps(accepted_components)),
        )

    def close(self) -> None:
        missing = [k for k in REQUIRED_META if not self.conn.execute(
            "SELECT 1 FROM meta WHERE key = ?", (k,)).fetchone()]
        if missing:
            raise ValueError(f"snapshot {self.path} is missing meta keys: {missing}")
        self.conn.commit()
        self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.close()
        else:
            self.conn.close()
            self.path.unlink(missing_ok=True)  # never leave a half-written snapshot behind


def read_truth(path: str | Path) -> dict:
    """Only the scorer calls this. The agent never does."""
    conn = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    row = conn.execute(
        "SELECT fault_type, component, variation, accepted_categories, accepted_components FROM truth"
    ).fetchone()
    conn.close()
    if row is None:
        raise ValueError(f"no truth row in {path}")
    return {
        "fault_type": row[0],
        "component": row[1],
        "variation": row[2],
        "accepted_categories": json.loads(row[3]),
        "accepted_components": json.loads(row[4]),
    }
