"""Shared telemetry: JSON logs with trace_id, and custom metrics with fixed names.

Metric names here map to Prometheus names used in telemetry/rules.yml:
  rca.http.server.duration_ms -> rca_http_server_duration_ms_bucket
  rca.http.server.requests    -> rca_http_server_requests_total
  rca.process.cpu             -> rca_process_cpu
  rca.process.memory_mb       -> rca_process_memory_mb
Check the real names in the Prometheus UI in week 2.
"""
import json
import logging
import os
import sys
import time

import psutil
from opentelemetry import metrics, trace

SERVICE = os.environ.get("OTEL_SERVICE_NAME", "unknown")
meter = metrics.get_meter("rca.demo")

REQ_DURATION = meter.create_histogram("rca.http.server.duration_ms", description="request duration in ms")
REQ_COUNT = meter.create_counter("rca.http.server.requests", description="requests by status class")

_proc = psutil.Process()
_proc.cpu_percent(None)


def _cpu(_options):
    yield metrics.Observation(_proc.cpu_percent(None) / 100.0)


def _mem(_options):
    yield metrics.Observation(_proc.memory_info().rss / 1e6)


meter.create_observable_gauge("rca.process.cpu", callbacks=[_cpu])
meter.create_observable_gauge("rca.process.memory_mb", callbacks=[_mem])


class JsonFormatter(logging.Formatter):
    def format(self, record):
        ctx = trace.get_current_span().get_span_context()
        return json.dumps({
            "ts": round(record.created, 3),
            "service": SERVICE,
            "severity": record.levelname.replace("WARNING", "WARN"),
            "message": record.getMessage(),
            "trace_id": format(ctx.trace_id, "032x") if ctx.is_valid else None,
        })


def setup_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.addHandler(handler)
    root.setLevel(logging.INFO)
    for noisy in ("httpx", "uvicorn.access"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logging.getLogger(SERVICE)


def add_http_metrics(app) -> None:
    @app.middleware("http")
    async def _metrics(request, call_next):
        if request.url.path.startswith(("/internal", "/healthz")):
            return await call_next(request)
        t0 = time.perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            route = request.scope.get("route")
            attrs = {"route": route.path if route else "unmatched", "status_class": f"{status // 100}xx"}
            REQ_DURATION.record((time.perf_counter() - t0) * 1000, attrs)
            REQ_COUNT.add(1, attrs)
