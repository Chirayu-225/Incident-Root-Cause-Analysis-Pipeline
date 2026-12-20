"""Run one method over snapshot files and score it.

Examples:
  python -m rca.eval.runner --method rules
  python -m rca.eval.runner --method agent --split tune --runs 3
  python -m rca.eval.runner --method agent --provider gemini --model gemma-4-31b-it --no-fallback
"""
from __future__ import annotations

import argparse
import json
import time
from functools import partial
from pathlib import Path

from rca.agent.loop import run_agent
from rca.backends.snapshot import SnapshotBackend
from rca.config import ROOT, load_env, settings
from rca.eval.baselines import llm_notools_baseline, rules_baseline
from rca.eval.report import summarize
from rca.eval.scoring import score
from rca.eval.trace import build_trace, write_trace
from rca.llm.client import BudgetStop, LLMClient, ScenarioTimeout
from rca.snapshot.writer import read_truth
from rca.validity import check_snapshot

METHODS = {
    "rules": rules_baseline,
    "llm_notools": llm_notools_baseline,
    "agent": run_agent,
    "agent_nodefense": partial(run_agent, defense=False),
}
NEEDS_LLM = {"llm_notools", "agent", "agent_nodefense"}


def _stop_reason(llm: LLMClient | None) -> str | None:
    """Checked before each scenario, so a limit never cuts the next one in the middle."""
    if llm is None or llm.offline:
        return None
    if llm.total_cap_reached():
        return f"request cap reached ({llm.total_cap} in total)"
    left = llm.daily_left()
    return f"daily budget left: {left}" if left is not None and left < llm.daily_reserve else None


def run(method: str, snapshots: Path, split: str, runs: int, out_dir: Path, offline: bool = False,
        timeout_s: float | None = None, no_fallback: bool | None = None, provider: str | None = None,
        model: str | None = None, request_cap: int | None = None, total_cap: int | None = None) -> list[dict]:
    load_env()
    timeout_s = timeout_s or settings().get("scenario_timeout_s")
    fn = METHODS[method]
    llm = None
    if method in NEEDS_LLM:
        llm = LLMClient(offline=offline, no_fallback=no_fallback, provider=provider, model=model,
                        request_cap=request_cap, total_cap=total_cap)
    configured = [f"{p['provider']}:{p['model']}" for p in llm.providers] if llm else []
    files = sorted(snapshots.glob("*.db"))
    if not files:
        raise SystemExit(f"no snapshot files in {snapshots}")

    out_dir.mkdir(parents=True, exist_ok=True)
    trace_dir = out_dir / "traces" / method
    trace_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    with open(out_dir / f"{method}.jsonl", "w", encoding="utf-8") as fout:
        for f in files:
            backend = SnapshotBackend(f)
            if split != "all" and backend.meta.get("split") != split:
                continue
            truth = read_truth(f)
            verdict = check_snapshot(f)  # decided from the recording alone, never from a method's answer
            if not verdict.valid:  # invalid or not covered by the frozen rule: not scored, but kept in the report
                status = "invalid" if verdict.covered else "not_covered"
                row = {"scenario": backend.meta["scenario_id"], "fault_type": truth["fault_type"],
                       "variation": truth["variation"], "method": method, "run": 0, "category_correct": False,
                       "component_correct": False, "evidence_validity": 0.0, "steps": 0, "latency_s": 0.0,
                       "error": None, "status": status, "invalid_reasons": verdict.reasons, "models": [],
                       "fallback_used": False, "usage": {}, "report": None}
                rows.append(row)
                fout.write(json.dumps(row) + "\n")
                (trace_dir / f"{row['scenario']}_run0.json").write_text(json.dumps(row, indent=1), encoding="utf-8")
                mark = "INV" if verdict.covered else "N/C"
                print(f"[{mark}] {row['scenario']}: not scored: {'; '.join(verdict.reasons)}")
                continue
            for run_i in range(runs):
                stop = _stop_reason(llm)
                if stop:
                    print(stop)
                    return rows
                t0 = time.time()
                if llm:
                    llm.start_scenario(timeout_s, run_i)
                try:
                    out = fn(backend, llm)
                except ScenarioTimeout as e:  # safety net: the method did not catch it
                    out = {"report": None, "calls": [], "steps": 0, "error": f"timeout: {e}", "usage": {},
                           "status": "timeout"}
                except BudgetStop as e:  # the same safety net for a request cap
                    out = {"report": None, "calls": [], "steps": 0, "error": str(e), "usage": {},
                           "status": "budget_stop"}
                finally:
                    if llm:
                        llm.end_scenario()
                if llm and llm.provider_failed and out.get("status") == "error":
                    out["status"] = "provider_failed"  # no fallback: the primary provider failed
                answered = sorted({e["answered_model"] for e in llm.trace if e["answered_model"]}) if llm else []
                mismatch = bool(llm) and any(e["answered_model"] not in (None, e["model"]) for e in llm.trace)
                if mismatch and out.get("status", "ok") == "ok":
                    out["status"] = "model_mismatch"
                latency = round(time.time() - t0, 2)
                row = {"scenario": backend.meta["scenario_id"], "fault_type": truth["fault_type"],
                       "variation": truth["variation"], "method": method, "run": run_i,
                       **score(out["report"], truth, out["calls"]),
                       "steps": out["steps"], "latency_s": latency, "error": out["error"],
                       "status": out.get("status", "ok"), "models": out["usage"].get("models", []),
                       "answered_models": answered, "model_mismatch": mismatch,
                       "requests": len([e for e in llm.trace if not e["cached"]]) if llm else 0,
                       "fallback_used": bool(out["usage"].get("fallback_calls")),
                       "configured_providers": configured, "no_fallback": bool(llm and llm.no_fallback),
                       "usage": out["usage"], "report": out["report"]}
                rows.append(row)
                fout.write(json.dumps(row) + "\n")
                (trace_dir / f"{row['scenario']}_run{run_i}.json").write_text(
                    json.dumps({**row, "calls": out["calls"]}, indent=1), encoding="utf-8")
                if llm:
                    trace = build_trace(row, llm.trace, out["calls"], truth, configured, llm.no_fallback)
                    write_trace(trace_dir, trace)
                mark = {"timeout": "TMO", "budget": "BUD", "provider_failed": "PRF", "budget_stop": "CAP",
                        "model_mismatch": "MIS"}.get(row["status"]) or (
                    "OK " if row["category_correct"] else "BAD")
                got = (out["report"] or {}).get("root_cause_category")
                print(f"[{mark}] {row['scenario']} run {run_i}: got {got}, "
                      f"truth {truth['fault_type']}, evidence {row['evidence_validity']}, "
                      f"status {row['status']}, models {row['models']}, "
                      f"answered by {answered or 'unknown'}")
                if row["fallback_used"]:
                    print(f"[WARN] {row['scenario']} run {run_i}: the primary provider failed and the "
                          f"fallback answered; see usage.log in the result file")
    return rows


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--method", choices=sorted(METHODS), required=True)
    ap.add_argument("--snapshots", default=str(ROOT / "snapshots" / "samples"))
    ap.add_argument("--split", choices=["all", "tune", "holdout"], default="all")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--out", default=str(ROOT / "results"))
    ap.add_argument("--timeout", type=float, default=None, help="seconds per scenario (default: settings.yaml)")
    ap.add_argument("--offline", action="store_true", help="use cached LLM replies only")
    ap.add_argument("--no-fallback", action="store_true", default=None,
                    help="use the primary provider only; a failure ends the run as provider_failed "
                         "(env var RCA_NO_FALLBACK=1 does the same)")
    ap.add_argument("--provider", help="provider from settings.yaml (default: llm.primary)")
    ap.add_argument("--model", help="model from settings.yaml (default: llm.primary)")
    ap.add_argument("--max-requests", type=int, help="HTTP requests per run; over it the run is a budget_stop")
    ap.add_argument("--max-requests-total", type=int, help="HTTP requests for the whole command")
    a = ap.parse_args()
    rows = run(a.method, Path(a.snapshots), a.split, a.runs, Path(a.out), a.offline, a.timeout, a.no_fallback,
               a.provider, a.model, a.max_requests, a.max_requests_total)
    table = summarize(rows)
    print("\n" + table)
    (Path(a.out) / f"summary_{a.method}.md").write_text(table + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
