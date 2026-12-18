"""Live backend: fixed query templates against Prometheus, Loki and Tempo.

The parity test (tests/test_parity.py) checks that this backend matches SnapshotBackend.
Traces: both backends expose only the trace universe (see rca/trace_universe.py).
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import httpx

from rca.backends.base import TelemetryBackend
from rca.config import ROOT, settings
from rca.trace_universe import TRACE_LIMIT, in_universe

LEVEL_NAMES = {"DEBUG": ["DEBUG"], "INFO": ["INFO"], "WARN": ["WARN", "WARNING"], "ERROR": ["ERROR", "CRITICAL"]}


def _hex_id(raw: str | None) -> str | None:
    """Tempo may return IDs as base64. Convert them to lowercase hex."""
    if not raw:
        return None
    if re.fullmatch(r"[0-9a-fA-F]+", raw):
        return raw.lower()
    try:
        return base64.b64decode(raw).hex()
    except ValueError:
        return raw


def _attr(attrs: list[dict], key: str):
    for a in attrs or []:
        if a.get("key") == key:
            v = a.get("value", {})
            return next(iter(v.values()), None) if v else None
    return None


class LiveBackend(TelemetryBackend):
    def __init__(self, alert_ts: int, window_start: int, alert_text: str, **kw):
        super().__init__(**kw)
        cfg = settings()["live"]
        self.prom, self.loki, self.tempo = cfg["prometheus_url"], cfg["loki_url"], cfg["tempo_url"]
        self.ledger = ROOT / cfg["deploy_ledger"]
        self.http = httpx.Client(timeout=180)
        self.cutoff_ts = int(alert_ts)
        self._alert = {"ts": int(alert_ts), "text": alert_text, "window_start": int(window_start)}
        self._err_cache: dict[tuple[int, int], set[str]] = {}

    def alert(self) -> dict:
        return dict(self._alert)

    def _get(self, url: str, params: dict) -> dict:
        r = self.http.get(url, params=params)
        try:
            r.raise_for_status()
        except httpx.HTTPStatusError as e:  # keep the type; add the start of the body to the message
            raise httpx.HTTPStatusError(f"{e} - body: {r.text[:500]}", request=e.request, response=r) from e
        return r.json()

    # Prometheus: only recording rules named rca:<metric> (see telemetry/rules.yml)
    def _metrics(self, service, metric, s, e):
        q = f'rca:{metric}{{service="{service}"}}'
        data = self._get(f"{self.prom}/api/v1/query_range", {"query": q, "start": s, "end": e, "step": self.step})
        result = data.get("data", {}).get("result", [])
        if not result:
            return []
        return [(int(float(ts)), float(v)) for ts, v in result[0]["values"]]

    # Loki: OTLP logs. service.name -> label service_name; severity_text and trace_id -> structured metadata
    def _logs(self, service, levels, substring, s, e):
        selector = '{service_name=~".+"}' if service == "any" else f'{{service_name="{service}"}}'
        names = [n for lv in levels for n in LEVEL_NAMES[lv]]
        q = f'{selector} | severity_text=~"{"|".join(names)}"'
        if substring:
            q += f' |~ "(?i){re.escape(substring).replace(chr(34), chr(92) + chr(34))}"'
        data = self._get(f"{self.loki}/loki/api/v1/query_range", {
            "query": q, "start": s * 10**9, "end": (e + 1) * 10**9 - 1, "limit": 5000, "direction": "backward"})
        rows = []
        for stream in data.get("data", {}).get("result", []):
            labels = stream.get("stream", {})
            sev = labels.get("severity_text", "INFO").upper().replace("WARNING", "WARN").replace("CRITICAL", "ERROR")
            for ts_ns, line in stream.get("values", []):
                rows.append({"ts": int(ts_ns) // 10**9, "service": labels.get("service_name", "unknown"),
                             "severity": sev, "message": line, "trace_id": labels.get("trace_id") or None})
        return rows

    # Tempo: search returns trace IDs and the matching spans. Never cut silently.
    def _search(self, params: dict) -> list[dict]:
        traces = self._get(f"{self.tempo}/api/search", {**params, "limit": TRACE_LIMIT}).get("traces", [])
        if len(traces) >= TRACE_LIMIT:
            raise RuntimeError(f"Tempo search reached the limit of {TRACE_LIMIT} traces; shorten the window")
        return traces

    def _error_trace_ids(self, s, e) -> set[str]:
        if (s, e) not in self._err_cache:
            found = self._search({"q": "{ status = error }", "start": s, "end": e, "spss": 1})
            self._err_cache[(s, e)] = {_hex_id(t["traceID"]).rjust(32, "0") for t in found}
        return self._err_cache[(s, e)]

    def universe_trace_ids(self, s, e) -> list[str]:
        """All trace IDs in the window that belong to the trace universe."""
        errs = self._error_trace_ids(s, e)
        ids = {_hex_id(t["traceID"]).rjust(32, "0") for t in self._search({"start": s, "end": e})}
        return sorted(t for t in ids if in_universe(t, errs))

    def _find_traces(self, service, min_duration_ms, status, s, e):
        cond = [f'resource.service.name = "{service}"', f"duration >= {int(min_duration_ms)}ms"]
        if status == "error":
            cond.append("status = error")
        elif status == "ok":
            cond.append("status != error")
        found = self._search({"q": "{ " + " && ".join(cond) + " } | select(name, status)",
                              "start": s, "end": e, "spss": 100})
        errs = self._error_trace_ids(s, e)
        out = []
        for t in found:
            tid = _hex_id(t["traceID"]).rjust(32, "0")
            if not in_universe(tid, errs):
                continue
            best = None
            for ss in t.get("spanSets") or [t.get("spanSet") or {}]:
                for sp in ss.get("spans", []):
                    start = int(sp["startTimeUnixNano"]) / 1e9
                    dur = int(sp.get("durationNanos", 0)) / 1e6
                    st = "error" if _attr(sp.get("attributes"), "status") == "error" else "ok"
                    if not (s <= start <= e) or dur < min_duration_ms or (status != "any" and st != status):
                        continue
                    if best is None or dur > best["duration_ms"]:  # one row per trace: its slowest matching span
                        best = {"trace_id": tid, "span_name": sp.get("name", ""), "duration_ms": dur,
                                "status": st, "start_ts": start}
            if best:
                out.append(best)
        return out

    def _trace_spans(self, trace_id):
        try:
            data = self._get(f"{self.tempo}/api/traces/{trace_id}", {})
        except httpx.HTTPStatusError:
            return []
        out = []
        for batch in data.get("batches", data.get("resourceSpans", [])):
            svc = _attr(batch.get("resource", {}).get("attributes"), "service.name") or "unknown"
            for scope in batch.get("scopeSpans", batch.get("instrumentationLibrarySpans", [])):
                for sp in scope.get("spans", []):
                    start = int(sp["startTimeUnixNano"])
                    code = (sp.get("status") or {}).get("code", 0)
                    out.append({
                        "trace_id": trace_id, "span_id": _hex_id(sp["spanId"]),
                        "parent_id": _hex_id(sp.get("parentSpanId")), "service": svc, "name": sp["name"],
                        "start_ts": start / 1e9, "duration_ms": (int(sp["endTimeUnixNano"]) - start) / 1e6,
                        "status": "error" if code in (2, "STATUS_CODE_ERROR") else "ok",
                    })
        return out

    # Deploy ledger: written by the fault injector and the noise generator
    def _deploys(self, s, e):
        if not Path(self.ledger).exists():
            return []
        rows = [json.loads(line) for line in Path(self.ledger).read_text().splitlines() if line.strip()]
        return [r for r in rows if s <= r["ts"] <= e]

    def _service_map(self):
        return [tuple(x) for x in settings()["service_map"]]
