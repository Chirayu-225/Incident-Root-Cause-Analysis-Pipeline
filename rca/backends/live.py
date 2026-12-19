"""Live backend: fixed query templates against Prometheus, Loki and Tempo.

The parity test (tests/test_parity.py) checks that this backend matches SnapshotBackend.
Traces: both backends expose only the trace universe (see rca/trace_universe.py).
"""
from __future__ import annotations

import base64
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

from rca.backends.base import TelemetryBackend
from rca.config import ROOT, settings
from rca.trace_universe import TRACE_LIMIT, in_universe

SLICE_S = 30            # every Tempo search runs in slices of this many seconds; neighbours overlap by 1 s
SLICE_MAX = 20_000      # a slice that returns this many traces may be cut off: stop, never go on silently
LOG_CHUNK_S = 10        # every Loki query covers at most this many seconds
LOG_LIMIT = 5000        # Loki's limit per query; a chunk that returns this many rows may be cut off
FETCH_WORKERS = 8       # parallel full-trace fetches in _find_traces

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
        self._span_cache: dict[tuple[int, int], list[list[dict]]] = {}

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
        rows = []
        for c0 in range(s, max(e, s) + 1, LOG_CHUNK_S):  # chunks do not overlap, so no row is read twice
            c1 = min(c0 + LOG_CHUNK_S - 1, e)
            data = self._get(f"{self.loki}/loki/api/v1/query_range", {
                "query": q, "start": c0 * 10**9, "end": (c1 + 1) * 10**9 - 1, "limit": LOG_LIMIT,
                "direction": "backward"})
            chunk = []
            for stream in data.get("data", {}).get("result", []):
                labels = stream.get("stream", {})
                sev = labels.get("severity_text", "INFO").upper().replace("WARNING", "WARN").replace(
                    "CRITICAL", "ERROR")
                for ts_ns, line in stream.get("values", []):
                    chunk.append({"ts": int(ts_ns) // 10**9, "service": labels.get("service_name", "unknown"),
                                  "severity": sev, "message": line, "trace_id": labels.get("trace_id") or None})
            if len(chunk) >= LOG_LIMIT:
                raise RuntimeError(f"Loki returned {len(chunk)} rows for {c0}..{c1}, the query limit; "
                                   f"the logs may be cut off")
            rows += chunk
        return rows

    # Tempo: search returns trace IDs and the matching spans. The window is searched in slices of SLICE_S seconds
    # (slice i covers [t0, min(t0 + SLICE_S, e)], so neighbours share one second). Results are merged by trace ID
    # and the spans of a trace seen in several slices are merged without duplicates. Never cut silently.
    def _search(self, params: dict, debug: list | None = None) -> list[dict]:
        """debug: an optional list; it gets one (slice start, slice end, trace IDs found) per slice."""
        s, e = int(params["start"]), int(params["end"])
        merged: dict[str, dict] = {}
        spans_of: dict[str, dict] = {}
        t0 = s
        while True:
            t1 = min(t0 + SLICE_S, e)
            traces = self._get(f"{self.tempo}/api/search",
                               {**params, "start": t0, "end": t1, "limit": TRACE_LIMIT}).get("traces", [])
            if len(traces) >= SLICE_MAX:
                raise RuntimeError(f"Tempo search for {t0}..{t1} returned {len(traces)} traces, the cut-off size "
                                   f"({SLICE_MAX}); the result may be cut off")
            if debug is not None:
                debug.append((t0, t1, {_hex_id(t["traceID"]).rjust(32, "0") for t in traces}))
            for t in traces:
                tid = _hex_id(t["traceID"]).rjust(32, "0")
                merged.setdefault(tid, t)
                seen = spans_of.setdefault(tid, {})
                for ss in t.get("spanSets") or [t.get("spanSet") or {}]:
                    for sp in ss.get("spans", []):
                        seen.setdefault(sp.get("spanID") or (sp.get("startTimeUnixNano"), sp.get("name")), sp)
            if t1 >= e:
                break
            t0 += SLICE_S
        out = []
        for tid, t in merged.items():
            t = {k: v for k, v in t.items() if k not in ("spanSet", "spanSets")}
            if spans_of[tid]:
                t["spanSets"] = [{"spans": list(spans_of[tid].values())}]
            out.append(t)
        return out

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

    def _universe_spans(self, s, e) -> list[list[dict]]:
        """The full spans of every universe trace in the window, one list per trace. Fetched once per window."""
        if (s, e) not in self._span_cache:
            ids = self.universe_trace_ids(s, e)
            with ThreadPoolExecutor(FETCH_WORKERS) as pool:  # a failed fetch raises here; nothing is cached then
                self._span_cache[(s, e)] = list(pool.map(self._fetch_spans, ids))
        return self._span_cache[(s, e)]

    # A Tempo search can return only some spans of a trace, so the values come from the full traces.
    # The rule is the one in SnapshotBackend._find_traces.
    def _find_traces(self, service, min_duration_ms, status, s, e):
        out = []
        for spans in self._universe_spans(s, e):
            best = None
            for sp in spans:
                if sp["service"] != service or sp["duration_ms"] < min_duration_ms or not s <= sp["start_ts"] <= e:
                    continue
                if status != "any" and sp["status"] != status:
                    continue
                if best is None or sp["duration_ms"] > best["duration_ms"]:  # one row per trace: its slowest match
                    best = {"trace_id": sp["trace_id"], "span_name": sp["name"], "duration_ms": sp["duration_ms"],
                            "status": sp["status"], "start_ts": sp["start_ts"]}
            if best:
                out.append(best)
        return out

    def _trace_spans(self, trace_id):
        try:
            return self._fetch_spans(trace_id)
        except httpx.HTTPStatusError:
            return []

    def _fetch_spans(self, trace_id) -> list[dict]:
        """All spans of one trace. Raises on an HTTP error."""
        data = self._get(f"{self.tempo}/api/traces/{trace_id}", {})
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
