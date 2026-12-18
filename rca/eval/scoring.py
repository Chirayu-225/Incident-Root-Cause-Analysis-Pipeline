from __future__ import annotations

from rca.eval.evidence import evidence_validity


def score(report: dict | None, truth: dict, calls: list[dict]) -> dict:
    if not report:
        return {"category_correct": False, "component_correct": False, "evidence_validity": 0.0}
    comp = report.get("component", "").lower()
    return {
        "category_correct": report["root_cause_category"] in truth["accepted_categories"],
        "component_correct": any(c.lower() in comp for c in truth["accepted_components"]),
        "evidence_validity": round(evidence_validity(report, calls), 3),
    }
