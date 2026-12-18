"""One interface, two backends (live and snapshot).

All checks, time alignment and output formatting live here, so both
backends return the same shape. The parity test checks this.
"""
from __future__ import annotations

import math
from abc import ABC, abstractmethod

from rca.config import settings

SEVERITIES = ("DEBUG", "INFO", "WARN", "ERROR")
TRACE_STATUS = ("ok", "error", "any")
MAX_POINTS = 60          # downsample long metric series
MAX_MESSAGE_CHARS = 300  # cut long log lines
MAX_TRACES = 20


class ToolError(ValueError):
    """A bad tool call. The message goes back to the model."""


def _r(x: float) -> float:
    return round(float(x), 3)


def _int_ts(x, name: str) -> int:
    try:
        return int(float(x))
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be unix seconds, got {x!r}") from None


class TelemetryBackend(ABC):
    def __init__(self, step: int | None = None, max_rows: int | None = None):
        s = settings()
        self.step = step or s["grid_step_s"]
        self.max_rows = max_rows or s["max_rows"]
        self.services = tuple(s["services"])
        self.metric_names = tuple(s["metrics"])
        self.cutoff_ts: int | None = None  # no data after this time (the alert time)

    # ---------- helpers ----------
    def align(self, start, end) -> tuple[int, int]:
        start, end = _int_ts(start, "start"), _int_ts(end, "end")
        if end < start:
            raise ToolError("end must be >= start")
        if self.cutoff_ts is not None:
            end = min(end, self.cutoff_ts)
        s = (start // self.step) * self.step
        e = math.ceil(end / self.step) * self.step
        if self.cutoff_ts is not None:
            e = min(e, (self.cutoff_ts // self.step) * self.step)
        return s, max(s, e)

    def _check_service(self, service: str, allow_any: bool = False) -> None:
        if allow_any and service == "any":
            return
        if service not in self.services:
            raise ToolError(f"unknown service {service!r}; use one of {list(self.services)}")

    # ---------- public tools ----------
    @abstractmethod
    def alert(self) -> dict:
        """{'ts': alert time, 'text': alert text, 'window_start': start of the incident window}"""

    def query_metrics(self, service: str, metric: str, start, end) -> dict:
        self._check_service(service)
        if metric not in self.metric_names:
            raise ToolError(f"unknown metric {metric!r}; use one of {list(self.metric_names)}")
        s, e = self.align(start, end)
        pts = sorted(
            (int(ts), _r(v)) for ts, v in self._metrics(service, metric, s, e)
            if v is not None and not math.isnan(v) and s <= ts <= e
        )
        vals = [v for _, v in pts]
        summary: dict = {"points": len(vals)}
        if vals:
            summary.update(min=min(vals), max=max(vals), mean=_r(sum(vals) / len(vals)),
                           first=vals[0], last=vals[-1])
        if len(pts) > MAX_POINTS:
            k = math.ceil(len(pts) / MAX_POINTS)
            pts = pts[::k]
        return {"service": service, "metric": metric, "start": s, "end": e,
                "points": [list(p) for p in pts], "summary": summary}

    def search_logs(self, service: str, severity: str = "INFO", substring: str = "", start=0, end=0) -> dict:
        self._check_service(service, allow_any=True)
        severity = severity.upper().replace("WARNING", "WARN")
        if severity not in SEVERITIES:
            raise ToolError(f"severity must be one of {list(SEVERITIES)} (minimum level)")
        substring = (substring or "")[:100]
        s, e = self.align(start, end)
        levels = SEVERITIES[SEVERITIES.index(severity):]
        rows = self._logs(service, levels, substring, s, e)
        rows = sorted(rows, key=lambda r: (r["ts"], r["service"], r["message"]))
        total = len(rows)
        rows = rows[-self.max_rows:]  # the latest lines are closest to the alert
        lines = [{"ts": int(r["ts"]), "service": r["service"], "severity": r["severity"],
                  "message": r["message"][:MAX_MESSAGE_CHARS], "trace_id": r.get("trace_id")} for r in rows]
        return {"count": total, "returned": len(lines), "lines": lines}

    def find_traces(self, service: str, min_duration_ms=0, status: str = "any", start=0, end=0) -> dict:
        self._check_service(service)
        if status not in TRACE_STATUS:
            raise ToolError(f"status must be one of {list(TRACE_STATUS)}")
        try:
            min_d = float(min_duration_ms)
        except (TypeError, ValueError):
            raise ToolError("min_duration_ms must be a number") from None
        s, e = self.align(start, end)
        found = self._find_traces(service, min_d, status, s, e)
        found = sorted(found, key=lambda t: (-t["duration_ms"], t["trace_id"]))
        traces = [{"trace_id": t["trace_id"], "span_name": t["span_name"], "duration_ms": _r(t["duration_ms"]),
                   "status": t["status"], "start_ts": int(t["start_ts"])} for t in found[:MAX_TRACES]]
        return {"count": len(found), "returned": len(traces), "traces": traces}

    def get_trace(self, trace_id: str) -> dict:
        trace_id = str(trace_id).strip().lower()
        spans = [sp for sp in self._trace_spans(trace_id)
                 if self.cutoff_ts is None or sp["start_ts"] <= self.cutoff_ts]
        if not spans:
            raise ToolError(f"trace {trace_id!r} not found")
        spans = sorted(spans, key=lambda sp: (sp["start_ts"], sp["span_id"]))
        return {"trace_id": trace_id, "spans": [
            {"span_id": sp["span_id"], "parent_id": sp["parent_id"] or None, "service": sp["service"],
             "name": sp["name"], "start_ts": _r(sp["start_ts"]), "duration_ms": _r(sp["duration_ms"]),
             "status": sp["status"]} for sp in spans]}

    def list_deploy_events(self, start, end) -> dict:
        s, e = self.align(start, end)
        events = sorted(self._deploys(s, e), key=lambda d: (d["ts"], d["service"]))
        return {"events": [{"ts": int(d["ts"]), "service": d["service"], "kind": d["kind"],
                            "detail": d.get("detail") or ""} for d in events][: self.max_rows]}

    def get_service_map(self) -> dict:
        return {"edges": sorted([list(x) for x in self._service_map()])}

    # ---------- backend-specific parts ----------
    @abstractmethod
    def _metrics(self, service, metric, s, e) -> list[tuple[int, float]]: ...

    @abstractmethod
    def _logs(self, service, levels, substring, s, e) -> list[dict]: ...

    @abstractmethod
    def _find_traces(self, service, min_duration_ms, status, s, e) -> list[dict]: ...

    @abstractmethod
    def _trace_spans(self, trace_id) -> list[dict]: ...

    @abstractmethod
    def _deploys(self, s, e) -> list[dict]: ...

    @abstractmethod
    def _service_map(self) -> list[tuple[str, str]]: ...
