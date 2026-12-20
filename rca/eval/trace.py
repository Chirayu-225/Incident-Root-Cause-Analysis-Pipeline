"""Per-run trace file: everything needed to inspect one agent (or baseline) run afterwards.

results/traces/<method>/<scenario_id>.json (run 0; later runs: <scenario_id>.run<i>.json) holds, for every HTTP
request the LLM client made: the messages sent, the raw reply, the parsed reply, the tool name and arguments, the
tool result exactly as it was sent back to the model, the prompt / completion / cached tokens, the provider, the
configured model and the model that answered, the seconds waited and the HTTP status. It also holds
the final answer and the run status.

Nothing here changes how a run behaves. results/ is ignored by git.
"""
from __future__ import annotations

import json
from pathlib import Path


def _tool_result_as_sent(messages: list[dict], call_id: str) -> str | None:
    """The text the model was shown for this call (wrapped and truncated by ToolRegistry.render)."""
    for m in messages:
        c = m.get("content") or ""
        wrapped = f'<tool_data call_id="{call_id}">' in c or c.startswith(f"Result of {call_id}:")
        if m.get("role") == "user" and wrapped:
            return c
    return None


def build_trace(row: dict, requests: list[dict], calls: list[dict], truth: dict | None = None,
                configured: list[str] | None = None, no_fallback: bool = False) -> dict:
    longest = max((r["messages"] for r in requests), key=len, default=[])  # holds every tool result sent
    out, tools_done = [], 0
    for n, r in enumerate(requests, 1):
        parsed = r.get("parsed") or {}
        e = {"request": n, "step": tools_done + 1, "provider": r["provider"], "model": r["model"],
             "answered_model": r["answered_model"], "finish_reason": r["finish_reason"],
             "estimated_tokens": r["estimated_tokens"],
             "http_status": r["status"], "answered_from_disk_cache": r["cached"],
             "prompt_tokens": r["prompt_tokens"], "completion_tokens": r["completion_tokens"],
             "cached_tokens": r["cached_tokens"], "waited_s": r["waited_s"], "interval_wait_s": r["interval_wait_s"],
             "latency_s": r["latency_s"], "error": r["error"], "parse_error": r["parse_error"],
             "messages": r["messages"], "raw_reply": r["raw_reply"], "reasoning": r["reasoning"],
             "parsed_reply": r["parsed"], "tool": None, "tool_args": None, "tool_result_as_sent": None}
        if parsed.get("action") == "call_tool":
            tools_done += 1
            e.update(tool=parsed.get("tool"), tool_args=parsed.get("args"),
                     tool_result_as_sent=_tool_result_as_sent(longest, f"call_{tools_done}"))
        out.append(e)
    return {"scenario": row["scenario"], "method": row["method"], "run": row["run"],
            "configured_providers": configured or [], "no_fallback": no_fallback,
            "truth": ({"fault_type": truth["fault_type"], "component": truth["component"],
                       "accepted_categories": truth["accepted_categories"],
                       "accepted_components": truth["accepted_components"]} if truth else None),
            "final": {"status": row["status"], "error": row["error"], "report": row["report"],
                      "category_correct": row["category_correct"], "component_correct": row["component_correct"],
                      "evidence_validity": row["evidence_validity"], "tool_calls": row["steps"],
                      "models": row.get("models", []), "answered_models": row.get("answered_models", []),
                      "model_mismatch": row.get("model_mismatch", False),
                      "fallback_used": row.get("fallback_used", False)},
            "requests": out, "tool_calls_raw": calls}


def trace_path(trace_dir: Path, scenario_id: str, run_i: int) -> Path:
    return trace_dir / (f"{scenario_id}.json" if run_i == 0 else f"{scenario_id}.run{run_i}.json")


def write_trace(trace_dir: Path, trace: dict) -> Path:
    path = trace_path(trace_dir, trace["scenario"], trace["run"])
    path.write_text(json.dumps(trace, indent=1, ensure_ascii=False), encoding="utf-8")
    return path
