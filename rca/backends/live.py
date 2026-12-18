"""Live backend: fixed query templates against Prometheus, Loki and Tempo.

UNTESTED until the Docker stack runs. The parity test (tests/test_parity.py)
is the check that this backend matches SnapshotBackend. Expect to adjust
label names and response parsing in week 2.
"""
from __future__ import annotations

import base64
import json
import re
from pathlib import Path

import httpx

from rca.backends.base import TelemetryBackend
from rca.config import ROOT, settings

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
        self.http = httpx.Client(timeout=30)
        self.cutoff_ts = int(alert_ts)
        self._alert = {"ts": int(alert_ts), "text": alert_text, "window_start": int(window_start)}

    def alert(self) -> dict:
        return dict(self._alert)

    def _get(self, url: str, params: dict) -> dict:
        r = self.http.get(url, params=params)
        r.raise_for_status()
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

    # Tempo: TraceQL search
    def _find_traces(self, service, min_duration_ms, status, s, e):
        cond = [f'resource.service.name = "{service}"', f"duration >= {int(min_duration_ms)}ms"]
        if status != "any":
            cond.append(f"status = {status}")
        data = self._get(f"{self.tempo}/api/search", {
            "q": "{ " + " && ".join(cond) + " }", "start": s, "end": e, "limit": 500, "spss": 3})
        out = []
        for t in data.get("traces", []):
            spans = [sp for ss in t.get("spanSets", []) for sp in ss.get("spans", [])]
            best = max(spans, key=lambda sp: int(sp.get("durationNanos", 0)), default=None)
            out.append({
                "trace_id": _hex_id(t["traceID"]).rjust(32, "0"),
                "span_name": (best or {}).get("name") or t.get("rootTraceName", ""),
                "duration_ms": int((best or {}).get("durationNanos", 0)) / 1e6 if best else t.get("durationMs", 0),
                "status": "error" if status == "error" else ("ok" if status == "ok" else "any"),
                "start_ts": int((best or t).get("startTimeUnixNano", 0)) / 1e9,
            })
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
