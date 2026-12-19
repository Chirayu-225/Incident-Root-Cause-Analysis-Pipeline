"""Live vs snapshot parity. Needs the Docker stack and one recorded scenario.

Run: RCA_PARITY_SNAPSHOT=snapshots/recorded/<file>.db pytest tests/test_parity.py
(Do not reset the stack between recording and this test.)
"""
import math
import os

import pytest

from rca.backends.snapshot import SnapshotBackend

PATH = os.environ.get("RCA_PARITY_SNAPSHOT")
pytestmark = pytest.mark.skipif(not PATH, reason="set RCA_PARITY_SNAPSHOT to run the parity test")


def same(a, b, path="") -> list[str]:
    if isinstance(a, float) or isinstance(b, float):
        ok = isinstance(a, (int, float)) and isinstance(b, (int, float)) and math.isclose(a, b, rel_tol=1e-3,
                                                                                            abs_tol=1e-6)
        return [] if ok else [f"{path}: {a} != {b}"]
    if isinstance(a, dict) and isinstance(b, dict):
        diffs = [f"{path}: keys {sorted(a)} != {sorted(b)}"] if a.keys() != b.keys() else []
        return diffs + [d for k in a.keys() & b.keys() for d in same(a[k], b[k], f"{path}.{k}")]
    if isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            return [f"{path}: length {len(a)} != {len(b)}"]
        return [d for i, (x, y) in enumerate(zip(a, b, strict=True)) for d in same(x, y, f"{path}.{i}")]
    return [] if a == b else [f"{path}: {a!r} != {b!r}"]


def test_parity():
    from rca.backends.live import LiveBackend

    snap = SnapshotBackend(PATH)
    a = snap.alert()
    live = LiveBackend(a["ts"], a["window_start"], a["text"])
    s, e = a["window_start"], a["ts"]
    calls = [("query_metrics", {"service": svc, "metric": m, "start": s, "end": e})
             for svc in ("api-service", "order-service", "postgres")
             for m in ("p95_latency_ms", "error_rate", "request_rate", "cpu_usage")]
    calls += [
        ("search_logs", {"service": "any", "severity": "ERROR", "substring": "", "start": s, "end": e}),
        ("search_logs", {"service": "order-service", "severity": "WARN", "substring": "", "start": s, "end": e}),
        ("search_logs", {"service": "api-service", "severity": "INFO", "substring": "orders", "start": s, "end": e}),
        ("find_traces", {"service": "order-service", "min_duration_ms": 0, "status": "any", "start": s, "end": e}),
        ("find_traces", {"service": "api-service", "min_duration_ms": 0, "status": "error", "start": s, "end": e}),
        ("list_deploy_events", {"start": s, "end": e}),
        ("get_service_map", {}),
    ]
    diffs, first = [], []  # `first`: trace-count summaries, shown before the per-field lines
    for tool, args in calls:
        want, got = getattr(snap, tool)(**args), getattr(live, tool)(**args)
        found = [f"{tool} {args}: {d}" for d in same(want, got)]
        if found and tool == "find_traces":  # diagnostics: which traces are only on one side
            a_ids, b_ids = {t["trace_id"] for t in want["traces"]}, {t["trace_id"] for t in got["traces"]}
            first.append(f"{tool} {args}: count snapshot {want['count']}, live {got['count']}; "
                         f"only in snapshot {sorted(a_ids - b_ids)[:3]}; only in live {sorted(b_ids - a_ids)[:3]}")
        diffs += found
    assert not diffs, "\n".join((first + diffs)[:60])
