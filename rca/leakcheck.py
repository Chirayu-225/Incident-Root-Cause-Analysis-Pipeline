"""Fail if a snapshot leaks the answer (fault names or test words) into data the agent can read.

Usage: python -m rca.leakcheck snapshots/samples      (a folder, or one .db file)
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import yaml

from rca.config import CATEGORIES, ROOT

# Columns the agent can read through tools, plus the alert text.
SCANNED = {"logs": ["message", "attrs_json"], "deploys": ["kind", "detail"], "spans": ["name"]}


def leak_terms() -> list[str]:
    catalog = yaml.safe_load((ROOT / "faults" / "catalog.yaml").read_text(encoding="utf-8"))
    terms = set(catalog.get("leak_terms", []))
    terms |= {c for c in CATEGORIES if c != "unknown"}
    terms |= {c.replace("_", " ") for c in CATEGORIES if c != "unknown"}
    return sorted(t.lower() for t in terms)


def scan(path: Path, terms: list[str]) -> list[str]:
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    hits = []
    for table, cols in SCANNED.items():
        for col in cols:
            for (text,) in conn.execute(f"SELECT DISTINCT {col} FROM {table} WHERE {col} IS NOT NULL"):
                low = str(text).lower()
                hits += [f"{table}.{col}: '{t}' in {str(text)[:80]!r}" for t in terms if t in low]
    row = conn.execute("SELECT value FROM meta WHERE key = 'alert_text'").fetchone()
    if row:
        low = json.loads(row[0]).lower()
        hits += [f"alert_text: '{t}'" for t in terms if t in low]
    conn.close()
    return hits


def main(argv: list[str]) -> int:
    folder = Path(argv[0]) if argv else ROOT / "snapshots"
    terms = leak_terms()
    files = [folder] if folder.is_file() else sorted(folder.rglob("*.db"))
    bad = 0
    for f in files:
        hits = scan(f, terms)
        if hits:
            bad += 1
            print(f"LEAK {f}:")
            for h in hits[:20]:
                print(f"  {h}")
    print(f"checked {len(files)} snapshot(s), {bad} with leaks")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
