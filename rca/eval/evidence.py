"""Deterministic evidence check. The harness looks up every value itself."""
from __future__ import annotations

import json
import math


def resolve(obj, path: str):
    cur = obj
    for part in str(path).split("."):
        if isinstance(cur, list):
            if not part.lstrip("-").isdigit():
                raise KeyError(path)
            cur = cur[int(part)]
        elif isinstance(cur, dict):
            cur = cur[part]
        else:
            raise KeyError(path)
    return cur


def _num(x):
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        raise TypeError("not a number")
    return float(x)


def check(pred: dict, calls: dict[str, dict]) -> tuple[bool, str]:
    call = calls.get(pred.get("call_id"))
    if call is None:
        return False, "unknown call_id"
    if "error" in call["result"]:
        return False, "cites a failed call"
    try:
        observed = resolve(call["result"], pred["field"])
    except (KeyError, IndexError):
        return False, "field not found"

    op, value = pred["op"], pred["value"]
    if op == "contains":
        return str(value).lower() in json.dumps(observed).lower(), "contains"
    if op == "eq" and isinstance(observed, str):  # whole-text match: trim spaces, ignore case, no substring
        return observed.strip().lower() == str(value).strip().lower(), "eq"
    try:
        obs, val = _num(observed), float(value)
    except (TypeError, ValueError):
        return False, "field or value is not a number"

    if op == "gt":
        return obs > val, "gt"
    if op == "lt":
        return obs < val, "lt"
    if op == "eq":
        return math.isclose(obs, val, rel_tol=1e-3, abs_tol=1e-9), "eq"
    if op == "ratio_gt":
        ref_call = calls.get(pred.get("ref_call_id"))
        if ref_call is None or "error" in ref_call["result"]:
            return False, "bad ref_call_id"
        try:
            ref = _num(resolve(ref_call["result"], pred["ref_field"]))
        except (KeyError, IndexError, TypeError):
            return False, "bad ref_field"
        if ref == 0:
            return False, "reference is zero"
        return obs / ref > val, "ratio_gt"
    return False, "unknown op"


def evidence_validity(report: dict | None, calls: list[dict]) -> float:
    if not report or not report.get("evidence"):
        return 0.0
    by_id = {c["call_id"]: c for c in calls}
    ok = sum(check(p, by_id)[0] for p in report["evidence"])
    return ok / len(report["evidence"])
