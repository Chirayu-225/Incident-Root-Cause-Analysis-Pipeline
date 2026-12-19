"""Export live telemetry for one time window into a snapshot file.

It reads through LiveBackend, so the snapshot holds the same grid-aligned
values the live tools return. That is what makes the parity test pass.
Traces: only the trace universe is saved (see rca/trace_universe.py).
"""
from __future__ import annotations

from pathlib import Path

from rca.backends.live import LiveBackend
from rca.config import settings
from rca.snapshot.writer import SnapshotWriter

MAX_TRACES = 20000  # the export stops with an error above this; it never cuts silently
MAX_TAIL_GAP_S = 90  # the last saved trace must start within this many seconds of the window end


def export(path: Path, *, scenario_id: str, split: str, alert_ts: int, alert_text: str, window_start: int,
           truth: dict, fault_start_ts: int | None = None, fault_s: int | None = None) -> Path:
    live = LiveBackend(alert_ts, window_start, alert_text, max_rows=100_000)
    s, e = live.align(window_start, alert_ts)
    with SnapshotWriter(path) as w:
        w.set_meta(scenario_id=scenario_id, alert_ts=alert_ts, alert_text=alert_text, window_start=window_start,
                   data_cutoff_ts=alert_ts, split=split, synthetic=False,
                   fault_start_ts=fault_start_ts, fault_s=fault_s)  # used only by rca.validity

        for svc in live.services:
            for m in live.metric_names:
                w.add_metrics([(ts, svc, m, v) for ts, v in live._metrics(svc, m, s, e)])

        for t0 in range(s, e + 1, 60):  # 1-minute chunks stay under Loki's query limit
            rows = live._logs("any", ("DEBUG", "INFO", "WARN", "ERROR"), "", t0, min(t0 + 59, e))
            w.add_logs([(r["ts"], r["service"], r["severity"], r["message"], r["trace_id"], None) for r in rows])

        trace_ids = live.universe_trace_ids(s, e)
        if len(trace_ids) > MAX_TRACES:
            raise RuntimeError(f"{len(trace_ids)} traces in the universe; the limit is {MAX_TRACES}")
        print(f"  saving {len(trace_ids)} traces", flush=True)
        last_start = None  # start of the latest saved trace
        for tid in trace_ids:
            spans = live._trace_spans(tid)
            w.add_spans([(sp["trace_id"], sp["span_id"], sp["parent_id"], sp["service"], sp["name"],
                          sp["start_ts"], sp["duration_ms"], sp["status"]) for sp in spans])
            if spans:
                start = min(sp["start_ts"] for sp in spans)
                last_start = start if last_start is None else max(last_start, start)

        w.add_deploys([(d["ts"], d["service"], d["kind"], d.get("detail", "")) for d in live._deploys(s, e)])
        w.add_service_map([tuple(x) for x in settings()["service_map"]])
        w.set_truth(truth["fault_type"], truth["component"], truth["variation"],
                    truth["accepted_categories"], truth["accepted_components"])
    gap = None if last_start is None else e - last_start
    print("  no trace saved" if gap is None else f"  last saved trace starts {gap:.0f} s before the window end")
    if gap is None or gap > MAX_TAIL_GAP_S:  # traces at the end of the window are missing
        path.unlink(missing_ok=True)  # do not leave a snapshot that looks complete
        raise RuntimeError("the export lost the end of the window: " + (
            "no trace was saved" if gap is None else f"the last saved trace starts {gap:.0f} s before the window "
            f"end (the limit is {MAX_TAIL_GAP_S} s)"))
    return path
