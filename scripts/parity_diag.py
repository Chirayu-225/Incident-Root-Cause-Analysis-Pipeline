"""Print the full difference between the snapshot and the live backend for the two parity find_traces calls.

Usage: python scripts/parity_diag.py snapshots/recorded/<id>.db   (needs the Docker stack still running)
Diagnostics only: it changes nothing and reads no API key.
"""
from __future__ import annotations

import sys
from collections import Counter

CALLS = [("order-service", "any"), ("api-service", "error")]
SHOW = 8


def compare_traces(snap: list[dict], live: list[dict], window_start: int = 0) -> dict:
    """Compare two full lists of {trace_id, duration_ms, status, start_ts, ...} rows, one row per trace."""
    a, b = {t["trace_id"]: t for t in snap}, {t["trace_id"]: t for t in live}
    only_snap, only_live = sorted(a.keys() - b.keys()), sorted(b.keys() - a.keys())
    both = sorted(a.keys() & b.keys())
    diff_dur = [abs(a[i]["duration_ms"] - b[i]["duration_ms"]) for i in both]
    changed = [i for i, d in zip(both, diff_dur, strict=True) if a[i]["status"] != b[i]["status"] or d > 1]

    def buckets(ids, rows):  # (start - window start) % 30, in 5 s buckets
        c = Counter(int(((rows[i]["start_ts"] - window_start) % 30) // 5) for i in ids)
        return {f"{k * 5}-{k * 5 + 5}": c.get(k, 0) for k in range(6)}
    return {"different_ids": changed, "count_snapshot": len(a), "count_live": len(b),
            "only_snapshot": only_snap, "only_live": only_live,
            "both": len(both), "different": len(changed), "max_duration_diff_ms": max(diff_dur, default=0.0),
            "buckets_only_snapshot": buckets(only_snap, a), "buckets_only_live": buckets(only_live, b)}


def _fmt_spans(spans, window_start):
    order = [f"{sp['duration_ms']:.0f}ms@{sp['start_ts'] - window_start:.0f}" for sp in spans
             if sp["service"] == "order-service"][:4]
    return f"{len(spans)} spans, order-service {order}"


def _view(label, spans, ws, s, e):
    """One line: the order-service spans as span_id, start - window start, duration, status. * = the slowest."""
    spans = [sp for sp in spans if sp["service"] == "order-service"]
    picked = None
    for sp in spans:  # the pick rule of both backends: the slowest span that starts inside the window
        if s <= sp["start_ts"] <= e and (picked is None or sp["duration_ms"] > picked["duration_ms"]):
            picked = sp
    shown = [f"{'*' if sp is picked else ''}{str(sp['span_id'])[:8]} +{sp['start_ts'] - ws:.1f}s "
             f"{sp['duration_ms']:.0f}ms {sp['status']}" for sp in spans[:6]]
    more = f" ... +{len(spans) - 6} more" if len(spans) > 6 else ""
    return f"  {label} ({len(spans)}): " + ("; ".join(shown) or "none") + more


def show_differing(ids, snap, live, ws, s, e, limit=SHOW):
    """For traces in both lists with a different duration or status: three views of the order-service spans."""
    from rca.backends.live import _attr, _hex_id

    q = '{ resource.service.name = "order-service" && duration >= 0ms } | select(name, status)'
    debug: list = []
    found = live._search({"q": q, "start": s, "end": e, "spss": 100}, debug)
    by_id = {_hex_id(t["traceID"]).rjust(32, "0"): t for t in found}
    for tid in ids[:limit]:
        rows = [dict(x) for x in snap.conn.execute(
            "SELECT span_id, start_ts, duration_ms, status, service FROM spans WHERE trace_id = ?", (tid,))]
        t = by_id.get(tid) or {}
        searched = [{"span_id": sp.get("spanID", ""), "start_ts": int(sp["startTimeUnixNano"]) / 1e9,
                     "duration_ms": int(sp.get("durationNanos", 0)) / 1e6, "service": "order-service",
                     "status": "error" if _attr(sp.get("attributes"), "status") == "error" else "ok"}
                    for ss in t.get("spanSets") or [t.get("spanSet") or {}] for sp in ss.get("spans", [])]
        print(f"T {tid[:12]}; slices with this trace: {sum(tid in ids_ for _, _, ids_ in debug)} of {len(debug)}")
        print(_view("A snapshot", rows, ws, s, e))
        print(_view("B live full", live._trace_spans(tid), ws, s, e))
        print(_view("C live search", searched, ws, s, e))


def main(path: str) -> int:
    from rca.backends.live import LiveBackend
    from rca.backends.snapshot import SnapshotBackend
    from rca.trace_universe import in_universe

    snap = SnapshotBackend(path)
    m = snap.alert()
    live = LiveBackend(m["ts"], m["window_start"], m["text"])
    ws = m["window_start"]
    s, e = live.align(ws, m["ts"])
    live_errs = live._error_trace_ids(s, e)
    snap_errs = {r[0] for r in snap.conn.execute("SELECT DISTINCT trace_id FROM spans WHERE status = 'error'")}
    print(f"{path}: window {s}..{e}; error traces: live {len(live_errs)}, snapshot {len(snap_errs)}")
    for service, status in CALLS:
        a = {t["trace_id"]: t for t in snap._find_traces(service, 0.0, status, s, e)}
        b = {t["trace_id"]: t for t in live._find_traces(service, 0.0, status, s, e)}
        r = compare_traces(list(a.values()), list(b.values()), ws)
        print(f"\n== find_traces {service} status={status}: snapshot {r['count_snapshot']}, live {r['count_live']}")
        print(f"only snapshot {len(r['only_snapshot'])}, only live {len(r['only_live'])}, both {r['both']}; "
              f"different duration/status {r['different']}, "
              f"largest duration difference {r['max_duration_diff_ms']:.1f} ms")
        print(f"one-sided by (start - window start) % 30: only snapshot {r['buckets_only_snapshot']}; "
              f"only live {r['buckets_only_live']}")
        if service == "order-service":
            show_differing(r["different_ids"], snap, live, ws, s, e)
        for tid in r["only_snapshot"][:SHOW]:
            t = a[tid]
            print(f"S {tid[:12]} {t['duration_ms']:.0f}ms {t['span_name']} start {t['start_ts']:.0f} "
                  f"(+{t['start_ts'] - ws:.0f}) live universe={in_universe(tid, live_errs)}; "
                  f"live {_fmt_spans(live._trace_spans(tid), ws)}")
        for tid in r["only_live"][:SHOW]:
            t = b[tid]
            rows = [dict(x) for x in snap.conn.execute(
                "SELECT service, start_ts, duration_ms FROM spans WHERE trace_id = ?", (tid,))]
            print(f"L {tid[:12]} {t['duration_ms']:.0f}ms {t['span_name']} start {t['start_ts']:.0f} "
                  f"(+{t['start_ts'] - ws:.0f}) snapshot {_fmt_spans(rows, ws)}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1]))
