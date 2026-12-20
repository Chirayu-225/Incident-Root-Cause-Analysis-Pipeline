"""Two baselines the agent must beat.

1. rules_baseline: fixed thresholds, no LLM.
2. llm_notools_baseline: the LLM gets a fixed telemetry summary and cannot call tools.
"""
from __future__ import annotations

from rca.agent.prompts import alert_message, notools_system_prompt
from rca.agent.schema import Action, Report
from rca.agent.tools import ToolRegistry
from rca.backends.base import TelemetryBackend
from rca.config import settings
from rca.llm.client import BudgetStop, LLMError, ScenarioTimeout, Usage


def _mean(vals):
    return sum(vals) / len(vals) if vals else 0.0


def _result(report: Report | None, reg: ToolRegistry, error=None, usage=None, status=None) -> dict:
    return {"report": report.model_dump() if report else None, "calls": reg.calls,
            "steps": len(reg.calls), "error": error, "usage": usage or {},
            "status": status or ("ok" if report else "error")}


def rules_baseline(backend: TelemetryBackend, llm=None) -> dict:
    reg = ToolRegistry(backend)
    a = backend.alert()
    start, end = a["window_start"], a["ts"]
    span = end - start
    early_end, late_start = start + span // 2, end - span // 4
    cache: dict = {}

    def metric(svc, m):
        if (svc, m) not in cache:
            cache[(svc, m)] = reg.call("query_metrics", {"service": svc, "metric": m, "start": start, "end": end})
        return cache[(svc, m)]

    def early_late(res):
        pts = res.get("points", [])
        return (_mean([v for t, v in pts if t <= early_end]), _mean([v for t, v in pts if t >= late_start]))

    def onset(res, thr):
        return next((t for t, v in res.get("points", []) if v > thr), None)

    def done(cat, comp, evidence, conf=0.6, action="Investigate the named component."):
        return _result(Report(root_cause_category=cat, component=comp, evidence=evidence,
                              confidence=conf, suggested_action=action), reg)

    # 1. A deploy right before errors start on the same service
    dcid, dres = reg.call("list_deploy_events", {"start": start, "end": end})
    for i, ev in enumerate(dres.get("events", [])):
        if ev["service"] not in backend.services:
            continue
        cid, res = metric(ev["service"], "error_rate")
        on = onset(res, 0.05)
        if on is not None and ev["ts"] <= on <= ev["ts"] + 180:
            cat = "bad_config_deploy" if ev["kind"] == "config" else "bad_code_deploy"
            return done(cat, ev["service"], [
                {"call_id": dcid, "field": f"events.{i}.kind", "op": "contains", "value": ev["kind"]},
                {"call_id": cid, "field": "summary.max", "op": "gt", "value": 0.05}], action="Roll back the change.")

    pool_max = settings()["db_pool_max"]
    # (service or None for every app service, metric, test(early, late, max, min), category,
    #  evidence (field, op, value from early))
    checks = [
        ("worker-service", "queue_length", lambda e, lt, mx, mn: lt > 50 and lt > 10 * max(e, 1),
         "queue_backlog", ("summary.last", "gt", lambda e: 50)),
        (None, "memory_mb", lambda e, lt, mx, mn: e > 0 and lt > 1.4 * e,
         "memory_leak", ("summary.max", "gt", lambda e: 1.4 * e)),
        (None, "cpu_usage", lambda e, lt, mx, mn: mx > 0.85,
         "cpu_saturation", ("summary.max", "gt", lambda e: 0.85)),
        ("order-service", "db_pool_in_use", lambda e, lt, mx, mn: mx >= 0.9 * pool_max,
         "db_pool_exhausted", ("summary.max", "gt", lambda e: 0.9 * pool_max - 0.01)),
        ("api-service", "cache_hit_rate", lambda e, lt, mx, mn: e > 0 and lt < 0.5 * e,
         "cache_stampede", ("summary.min", "lt", lambda e: 0.5 * e)),
        ("redis", "error_rate", lambda e, lt, mx, mn: lt > 0.2,
         "dependency_failure", ("summary.max", "gt", lambda e: 0.2)),
        ("postgres", "p95_latency_ms", lambda e, lt, mx, mn: e > 0 and lt > 3 * e,
         "slow_db_query", ("summary.max", "gt", lambda e: 3 * e)),
    ]
    app_services = [s for s in backend.services if s not in ("postgres", "redis")]
    for svc, m, test, cat, (field, op, val) in checks:
        for s in ([svc] if svc else app_services):
            cid, res = metric(s, m)
            if not res.get("points"):
                continue
            e, late = early_late(res)
            if test(e, late, res["summary"]["max"], res["summary"]["min"]):
                comp = "order-service -> postgres" if s == "postgres" else s
                return done(cat, comp, [{"call_id": cid, "field": field, "op": op, "value": round(val(e), 3)}])

    # 3. Fallback: the service whose p95 latency grew most
    best = None
    for s in app_services:
        cid, res = metric(s, "p95_latency_ms")
        e, late = early_late(res)
        if e > 0 and (best is None or late / e > best[0]):
            best = (late / e, s, cid, e)
    if best and best[0] > 2:
        return done("network_latency", best[1],
                    [{"call_id": best[2], "field": "summary.max", "op": "gt", "value": round(best[3], 3)}], 0.3)
    return done("unknown", "unknown", [{"call_id": dcid, "field": "events", "op": "contains", "value": ""}], 0.1)


def llm_notools_baseline(backend: TelemetryBackend, llm, defense: bool = True) -> dict:
    reg = ToolRegistry(backend, defense=defense)
    a = backend.alert()
    start, end = a["window_start"], a["ts"]
    lines = []
    for s in backend.services:
        for m in backend.metric_names:
            cid, res = reg.call("query_metrics", {"service": s, "metric": m, "start": start, "end": end})
            if res.get("points"):
                lines.append(f"{cid} query_metrics {s} {m}: summary={res['summary']}")
    for sev in ("ERROR", "WARN"):
        cid, res = reg.call("search_logs", {"service": "any", "severity": sev, "substring": "",
                                            "start": start, "end": end})
        lines.append(reg.render(cid, res))
    cid, res = reg.call("list_deploy_events", {"start": start, "end": end})
    lines.append(reg.render(cid, res))

    usage = Usage()
    messages = [{"role": "system", "content": notools_system_prompt(defense)},
                {"role": "user", "content": alert_message(a) + "\n\nTelemetry summary:\n" + "\n".join(lines)}]
    try:
        action, meta = llm.complete(messages, Action)
        usage.add(meta)
        if action.action != "final":
            messages += [{"role": "assistant", "content": action.model_dump_json(exclude_none=True)},
                         {"role": "user", "content": "Tools are not available. Reply with the final report."}]
            action, meta = llm.complete(messages, Action)
            usage.add(meta)
    except ScenarioTimeout as e:
        return _result(None, reg, f"timeout: {e}", usage.as_dict(), "timeout")
    except BudgetStop as e:
        return _result(None, reg, str(e), usage.as_dict(), "budget_stop")
    except LLMError as e:
        return _result(None, reg, str(e), usage.as_dict())
    return _result(action.report, reg, None if action.report else "no report", usage.as_dict())
