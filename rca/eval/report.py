"""Summary tables with 95% confidence intervals.

Usage: python -m rca.eval.report results/*.jsonl
"""
from __future__ import annotations

import json
import math
import sys
from collections import defaultdict
from pathlib import Path


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return 0.0, 0.0
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    m = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return (c - m) / d, (c + m) / d


def _pct(x: float) -> str:
    return f"{100 * x:.0f}%"


def summarize(rows: list[dict]) -> str:
    """Tables over the scored rows. Invalid scenarios, and scenarios the frozen validity rule does not
    cover, are not scored, but they are listed with their reasons."""
    invalid = [r for r in rows if r.get("status") == "invalid"]
    not_covered = [r for r in rows if r.get("status") == "not_covered"]
    stopped = [r for r in rows if r.get("status") == "budget_stop"]  # a request cap, not an answer
    failed = [r for r in rows if r.get("status") == "provider_failed"]  # the API failed, not the model
    rows = [r for r in rows
            if r.get("status") not in ("invalid", "not_covered", "budget_stop", "provider_failed")]
    by_method: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_method[r["method"]].append(r)

    out = ["| Method | Runs | Cause accuracy (95% CI) | Component accuracy | Evidence validity "
           "| Mean steps | Mean tokens | Mean latency (s) | Errors | Timeout / budget |",
           "|---|---|---|---|---|---|---|---|---|---|"]
    for method, rs in sorted(by_method.items()):
        n = len(rs)
        k = sum(r["category_correct"] for r in rs)
        lo, hi = wilson(k, n)
        tokens = [r["usage"].get("prompt_tokens", 0) + r["usage"].get("completion_tokens", 0) for r in rs]
        out.append(
            f"| {method} | {n} | {_pct(k / n)} ({_pct(lo)}–{_pct(hi)}) "
            f"| {_pct(sum(r['component_correct'] for r in rs) / n)} "
            f"| {_pct(sum(r['evidence_validity'] for r in rs) / n)} "
            f"| {sum(r['steps'] for r in rs) / n:.1f} | {sum(tokens) / n:.0f} "
            f"| {sum(r['latency_s'] for r in rs) / n:.1f} | {sum(bool(r['error']) for r in rs)} "
            f"| {sum(r.get('status') in ('timeout', 'budget') for r in rs)} |")

    faults = sorted({r["fault_type"] for r in rows})
    methods = sorted(by_method)
    out += ["", "Cause accuracy by fault type:", "",
            "| Fault | " + " | ".join(methods) + " |", "|---|" + "---|" * len(methods)]
    for f in faults:
        cells = []
        for m in methods:
            rs = [r for r in by_method[m] if r["fault_type"] == f]
            cells.append(f"{sum(r['category_correct'] for r in rs)}/{len(rs)}" if rs else "–")
        out.append(f"| {f} | " + " | ".join(cells) + " |")

    models = sorted({m for r in rows for m in r["usage"].get("models", [])})
    if models:
        out += ["", "Models: " + ", ".join(models)]
    mismatched = [r for r in rows if r.get("model_mismatch")]
    if mismatched:
        names = ", ".join(f"{r['scenario']} ({'/'.join(r['answered_models'])})" for r in mismatched)
        out += ["", f"WARNING model_mismatch, another model answered: {len(mismatched)} run(s): {names}"]
    for title, group in (("Stopped at a request cap (budget_stop, not scored)", stopped),
                         ("The provider failed (provider_failed, not scored)", failed)):
        if group:
            out += ["", f"{title}: {len(group)} run(s): " + ", ".join(r["scenario"] for r in group)]

    bad = {r["scenario"]: r for r in invalid}  # one entry per scenario, even if several methods listed it
    uncovered = {r["scenario"]: r for r in not_covered}
    scored = {r["scenario"] for r in rows}
    out += ["", f"Scenarios: {len(scored)} scored, {len(bad)} invalid (not scored)"
                + (f", {len(uncovered)} not covered by the validity rule (not scored)" if uncovered else "")]
    for title, group in (("Invalid scenarios", bad), ("Scenarios not covered by the validity rule", uncovered)):
        if not group:
            continue
        out += ["", f"{title}: {len(group)}", "", "| Scenario | Fault | Reason |", "|---|---|---|"]
        for sid, r in sorted(group.items()):
            reason = "; ".join(r.get("invalid_reasons") or [r["status"]]).replace("|", "/")
            out.append(f"| {sid} | {r['fault_type']} | {reason} |")
    return "\n".join(out)


def load(paths: list[str]) -> list[dict]:
    rows = []
    for p in paths:
        rows += [json.loads(line) for line in Path(p).read_text(encoding="utf-8").splitlines() if line.strip()]
    return rows


if __name__ == "__main__":
    print(summarize(load(sys.argv[1:])))
