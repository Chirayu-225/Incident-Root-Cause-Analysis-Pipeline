"""Per-scenario tables for the evaluation report. Only reads result rows; it never changes how a row is scored.

Usage: python -m rca.eval.per_scenario --results results/ [more result folders]

Reads <folder>/rules.jsonl, <folder>/llm_notools.jsonl and <folder>/agent.jsonl (the files that exist) and prints:
1. For each scenario and method: runs correct out of the runs scored, for the cause and for the component.
2. For each scenario: provider_failed rows (failed attempts), timeouts and model_mismatch rows.
3. The invalid and not-covered scenarios with their reasons. They are not scored and not in table 1.

A row is scored unless its status is invalid, not_covered, budget_stop or provider_failed: the same rule as
rca.eval.report.summarize. A timeout is scored (as wrong). The runner overwrites <method>.jsonl at every command, so to
keep a failed attempt, run the repeat with another --out folder and give both folders here: a failed row is counted in
table 2, and a scored row of the same (method, scenario, run) in a later folder is the one that is scored.
"""
from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path

METHODS = ("rules", "llm_notools", "agent")
NOT_SCORED = ("invalid", "not_covered", "budget_stop", "provider_failed")  # as in rca.eval.report.summarize


def load_rows(folders: list[Path]) -> list[dict]:
    rows = []
    for folder in folders:
        for method in METHODS:
            path = folder / f"{method}.jsonl"
            if path.exists():
                rows += [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows


def _status(row: dict) -> str:
    return row.get("status", "ok")  # rows written before the status field existed


def tables(rows: list[dict]) -> str:
    unscored: dict[str, dict] = {}  # invalid / not covered scenarios, with the reasons
    for r in rows:
        if _status(r) in ("invalid", "not_covered"):
            u = unscored.setdefault(r["scenario"], {"fault": r["fault_type"], "status": _status(r), "reasons": []})
            u["reasons"] += [x for x in (r.get("invalid_reasons") or []) if x not in u["reasons"]]

    scored: dict[tuple, dict] = {}  # one row per (method, scenario, run); a later row replaces an earlier one
    faults: dict[str, str] = {}
    failures: dict[str, dict] = defaultdict(lambda: {"provider_failed": 0, "timeout": 0, "model_mismatch": 0})
    for r in rows:
        s = r["scenario"]
        if s in unscored:
            continue
        faults[s] = r["fault_type"]
        st = _status(r)
        failures[s]["provider_failed"] += st == "provider_failed"
        failures[s]["timeout"] += st == "timeout"
        failures[s]["model_mismatch"] += bool(r.get("model_mismatch")) or st == "model_mismatch"
        if st not in NOT_SCORED:
            scored[(r["method"], s, r.get("run", 0))] = r

    present = [m for m in METHODS if any(k[0] == m for k in scored)]
    order = sorted(faults, key=lambda s: (faults[s], s))

    def cell(method: str, s: str, field: str) -> str:
        rs = [r for k, r in scored.items() if k[0] == method and k[1] == s]
        return f"{sum(bool(r[field]) for r in rs)}/{len(rs)}" if rs else "-"

    head = ["Scenario", "Fault"] + [f"{m} {x}" for m in present for x in ("cause", "component")]
    out = ["Runs correct out of runs scored (cause, component). '-' means no scored run.", "",
           "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for s in order:
        out.append("| " + " | ".join([s, faults[s]] + [cell(m, s, f) for m in present
                                                         for f in ("category_correct", "component_correct")]) + " |")
    pooled = []
    for m in present:
        rs = [r for k, r in scored.items() if k[0] == m]
        pooled += [f"{sum(bool(r[f]) for r in rs)}/{len(rs)}" for f in ("category_correct", "component_correct")]
    out.append("| **All scenarios (pooled runs)** |  | " + " | ".join(pooled) + " |")

    out += ["", "Failed attempts and warnings per scenario (all methods and runs added up):", "",
            "| Scenario | Fault | provider_failed rows | timeouts | model_mismatch rows |", "|---|---|---|---|---|"]
    for s in order:
        f = failures[s]
        out.append(f"| {s} | {faults[s]} | {f['provider_failed']} | {f['timeout']} | {f['model_mismatch']} |")
    out.append(f"| **Total** |  | {sum(f['provider_failed'] for f in failures.values())} "
               f"| {sum(f['timeout'] for f in failures.values())} "
               f"| {sum(f['model_mismatch'] for f in failures.values())} |")

    out += ["", f"Invalid or not covered by the validity rule (not scored): {len(unscored)}"]
    if unscored:
        out += ["", "| Scenario | Fault | Status | Reasons |", "|---|---|---|---|"]
        for s, u in sorted(unscored.items()):
            reasons = "; ".join(u["reasons"]).replace("|", "/")
            out.append(f"| {s} | {u['fault']} | {u['status']} | {reasons} |")
    return "\n".join(out)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--results", nargs="+", default=["results"], help="result folder(s) with <method>.jsonl files")
    a = ap.parse_args()
    print(tables(load_rows([Path(p) for p in a.results])))


if __name__ == "__main__":
    main()
