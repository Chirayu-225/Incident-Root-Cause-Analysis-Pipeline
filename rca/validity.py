"""Validity rule for a recorded scenario. See docs/validity-rule.md.

A scenario is valid only if both checks pass:
  alert check    the alert in the snapshot matches the scenario's alert and fired inside the fault window
  symptom check  at least one signal of the fault (faults/catalog.yaml, `symptom`) moves clearly from the
                 pre-fault baseline during the fault window

The check reads the snapshot file and the two YAML files (catalog and scenario list). It uses no network, no
LLM and no agent or baseline result, and must never do so: validity is decided from the recording alone.

A frozen rule judges only the faults in `validity.covers`. A snapshot of any other fault is "not covered": it is
neither valid nor invalid, and it is never scored.

Usage:
  python -m rca.validity snapshots/recorded            (a folder, or .db files)
  python -m rca.validity --todo                        (thresholds that are not calibrated yet)
Exit code 1 if any snapshot is invalid. A snapshot that is not covered does not change the exit code.
"""
from __future__ import annotations

import argparse
import json
import math
import sqlite3
import sys
from dataclasses import dataclass, field
from pathlib import Path

from rca.catalog import catalog, fill, resolve, scenarios

SEVERITIES = ("DEBUG", "INFO", "WARN", "ERROR")


@dataclass
class Validity:
    scenario_id: str
    valid: bool
    reasons: list[str]          # why it is invalid, or which signals passed when it is valid
    measured: dict = field(default_factory=dict)   # signal id -> numbers behind the decision
    rule_version: int | None = None
    rule_status: str | None = None                 # "draft" until the thresholds are calibrated and frozen
    covered: bool = True        # False: the frozen rule does not judge this fault (valid is then False too)


def _covers(cfg: dict, fault: str) -> bool:
    """A draft rule judges every fault. A frozen one judges only the faults it lists."""
    return cfg.get("status") != "frozen" or fault in cfg.get("covers", [])


def _norm(text: str) -> str:
    return " ".join(str(text).lower().split())


def _stat(values: list[float], how: str) -> float:
    return {"max": max, "min": min, "last": lambda v: v[-1],
            "mean": lambda v: sum(v) / len(v)}[how](values)


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]


def _compare(observed: float, base: float, how: str, direction: str, thr: float,
             min_baseline: float = 1e-9) -> tuple[bool, str]:
    up = direction == "up"
    if how == "ratio":
        if base <= min_baseline:
            return False, f"baseline {base:g} is too small for a ratio"
        r = observed / base
        need = f"need {'>=' if up else '<='} {thr:g}"
        return (r >= thr if up else r <= thr), f"{observed:g} / baseline {base:g} = {r:.2f} ({need})"
    ok = (observed >= thr and base < thr) if up else (observed <= thr and base > thr)
    need = f"need {'>=' if up else '<='} {thr:g} and a baseline on the other side"
    return ok, f"{observed:g} vs baseline {base:g} ({need})"


class _Windows:
    """Baseline = before the fault, minus the first minute. Fault = from the fault start to the alert."""

    def __init__(self, meta: dict, cfg: dict):
        self.base_lo = int(meta["window_start"]) + int(cfg.get("baseline_skip_s", 60))
        self.base_hi = int(meta["fault_start_ts"])
        self.fault_lo = int(meta["fault_start_ts"])
        self.fault_hi = int(meta["alert_ts"])
        self.min_points = int(cfg.get("min_points", 4))
        self.log_rate_ratio = float(cfg.get("log_rate_ratio", 3))


def _eval_metric(conn, sig, thr, w: _Windows) -> dict:
    def rows(metric, lo, hi_clause, hi):
        return dict(conn.execute(
            f"SELECT ts, value FROM metrics WHERE service = ? AND metric = ? AND ts >= ? AND ts {hi_clause} ? "
            "AND value IS NOT NULL", (sig["service"], metric, lo, hi)))

    def pts(lo, hi_clause, hi):
        found = rows(sig["metric"], lo, hi_clause, hi)
        if sig["metric"] == "error_rate":
            # The series does not exist before the first error. Requests without it mean 0 errors;
            # no requests either is a telemetry gap and adds nothing.
            found = {**dict.fromkeys(rows("request_rate", lo, hi_clause, hi), 0.0), **found}
        return [found[t] for t in sorted(found)]
    base, fault = pts(w.base_lo, "<", w.base_hi), pts(w.fault_lo, "<=", w.fault_hi)
    if len(base) < w.min_points or len(fault) < w.min_points:
        return {"passed": False, "note": f"not enough data (baseline {len(base)}, fault {len(fault)} points)"}
    b, o = sum(base) / len(base), _stat(fault, sig.get("stat", "max"))
    ok, text = _compare(o, b, sig["compare"], sig["direction"], thr, sig.get("min_baseline", 1e-9))
    return {"passed": ok, "baseline": b, "observed": o, "note": text}


def _eval_log(conn, sig, thr, w: _Windows) -> dict:
    levels = SEVERITIES[SEVERITIES.index(sig.get("severity", "ERROR")):]
    pats = [p.lower() for p in sig.get("patterns") or [""]]
    marks = ",".join("?" * len(levels))

    def count(lo, hi_clause, hi):
        rows = conn.execute(
            f"SELECT message FROM logs WHERE (? = 'any' OR service = ?) AND severity IN ({marks}) "
            f"AND ts >= ? AND ts {hi_clause} ?", (sig["service"], sig["service"], *levels, lo, hi))
        return sum(any(p in m.lower() for p in pats) for (m,) in rows)
    cb, cf = count(w.base_lo, "<", w.base_hi), count(w.fault_lo, "<=", w.fault_hi)
    rb = cb / max(1, w.base_hi - w.base_lo)
    rf = cf / max(1, w.fault_hi - w.fault_lo)
    ok = cf >= thr and (cb == 0 or rf >= w.log_rate_ratio * rb)
    return {"passed": ok, "baseline": cb, "observed": cf,
            "note": f"{cf} matching lines in the fault window vs {cb} in the baseline (need >= {thr:g} and "
                    f"{'no baseline lines' if cb == 0 else f'a rate {w.log_rate_ratio:g}x the baseline'})"}


def _eval_span(conn, sig, thr, w: _Windows) -> dict:
    def measure(lo, hi_clause, hi):
        rows = conn.execute(
            f"SELECT duration_ms, status FROM spans WHERE service = ? AND start_ts >= ? AND start_ts {hi_clause} ?",
            (sig["service"], lo, hi)).fetchall()
        if len(rows) < w.min_points:
            return None, len(rows)
        if sig["measure"] == "p95_duration_ms":
            return _p95([d for d, _ in rows]), len(rows)
        return sum(s == "error" for _, s in rows) / len(rows), len(rows)
    (b, nb), (o, nf) = measure(w.base_lo, "<", w.base_hi), measure(w.fault_lo, "<=", w.fault_hi)
    if b is None or o is None:
        return {"passed": False, "note": f"not enough spans (baseline {nb}, fault {nf})"}
    ok, text = _compare(o, b, sig["compare"], sig["direction"], thr, sig.get("min_baseline", 1e-9))
    return {"passed": ok, "baseline": b, "observed": o, "note": text}


EVAL = {"metric": _eval_metric, "log": _eval_log, "span": _eval_span}


def _threshold(sig: dict, strength):
    thr = sig["threshold"]
    if isinstance(thr, dict):
        return thr.get(strength)
    return thr


def _check(conn, path: Path, cat: dict, scen: dict) -> Validity:
    cfg = cat.get("validity", {})
    meta = {k: json.loads(v) for k, v in conn.execute("SELECT key, value FROM meta")}
    sid = meta.get("scenario_id") or path.stem
    out = Validity(sid, False, [], {}, cfg.get("version"), cfg.get("status"))

    entry = next((s for s in scen["scenarios"] if s["id"] == sid), None)
    row = conn.execute("SELECT fault_type FROM truth").fetchone()
    truth_fault = row[0] if row else None
    fault = entry["fault"] if entry else truth_fault
    if entry and truth_fault and truth_fault != entry["fault"]:
        out.reasons.append(f"the truth row says {truth_fault} but the scenario list says {entry['fault']}")
        return out
    if fault not in cat["faults"]:
        out.reasons.append("cannot tell which fault this snapshot holds (not in the scenario list, no truth row)")
        return out
    if not _covers(cfg, fault):
        out.covered = False
        out.reasons.append(f"{fault} is not covered by the frozen rule (version {cfg.get('version')})")
        return out
    try:
        params = resolve(fault, entry["service"] if entry else None, entry["strength"] if entry else None)
    except KeyError as e:
        out.reasons.append(f"the scenario does not match the catalog: {e.args[0]}")
        return out

    # ---- a. alert check ----
    alert_ok, alert_reasons = True, []
    if not meta.get("alert_text") or not meta.get("alert_ts"):
        alert_ok, alert_reasons = False, ["no alert in the snapshot (alert_text or alert_ts is empty)"]
    else:
        if _norm(meta["alert_text"]) != _norm(params["alert"]):
            alert_ok = False
            alert_reasons.append(
                f"alert {meta['alert_text']!r} does not match the scenario's alert {params['alert']!r}")
        if meta.get("fault_start_ts") is None or meta.get("fault_s") is None:
            alert_ok = False
            alert_reasons.append("no fault_start_ts in the snapshot (recorded before the validity rule)")
        else:
            after = int(meta["alert_ts"]) - int(meta["fault_start_ts"])
            lo = int(cfg.get("alert_min_after_fault_s", 60))
            hi = int(meta["fault_s"]) + int(cfg.get("alert_slack_s", 120))
            if not lo <= after <= hi:
                alert_ok = False
                alert_reasons.append(
                    f"the alert fired {after} s after the fault started; the fault window allows {lo}..{hi} s")

    # ---- b. symptom check ----
    sym_ok, sym_reasons, passed = False, [], []   # passed: ids of the signals that moved
    if meta.get("fault_start_ts") is None or not meta.get("alert_ts"):
        sym_reasons.append("cannot check the symptom without fault_start_ts and alert_ts")
    else:
        w = _Windows(meta, cfg)
        for sig in fill((cat["faults"][fault].get("symptom") or {}).get("signals", []), params):
            thr = _threshold(sig, params["strength"])
            res = ({"passed": False, "note": f"no threshold for strength {params['strength']}"} if thr is None
                   else EVAL[sig["kind"]](conn, sig, float(thr), w))
            res.update(kind=sig["kind"], threshold=thr, basis=sig.get("basis"), todo=bool(sig.get("todo")))
            out.measured[sig["id"]] = res
            if res["passed"]:
                passed.append(sig["id"])
            else:
                sym_reasons.append(f"{sig['id']}: {res['note']}")
        sym_ok = bool(passed)
        if not out.measured:
            sym_reasons.append("the catalog lists no symptom signal for this fault")
        elif not sym_ok:
            sym_reasons.insert(0, "no signal moved clearly from the baseline")

    out.valid = alert_ok and sym_ok
    out.reasons = (["alert fired in the fault window", "moved: " + ", ".join(passed)] if out.valid
                   else alert_reasons + ([] if sym_ok else sym_reasons))
    return out


def check_snapshot(path: str | Path, cat: dict | None = None, scen: dict | None = None) -> Validity:
    """Decide validity from one snapshot file. No network, no LLM."""
    path = Path(path)
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return _check(conn, path, cat or catalog(), scen or scenarios())
    finally:
        conn.close()


def todo_signals(cat: dict | None = None) -> list[str]:
    """Thresholds that are derived or guessed and still need calibration on tune recordings.

    With a frozen rule, the global settings are accepted as they are and the faults it does not cover wait for a
    later version. Both stay in the list, with a label.
    """
    cat = cat or catalog()
    cfg = cat.get("validity", {})
    accepted = "accepted, not calibrated: " if cfg.get("status") == "frozen" else ""
    guessed = ("alert_", "min_", "log_")
    lines = [f"{accepted}validity.{k}: {v}" for k, v in cfg.items() if k.startswith(guessed)]
    for fault, spec in cat["faults"].items():
        later = "" if _covers(cfg, fault) else "later version: "
        for sig in (spec.get("symptom") or {}).get("signals", []):
            if sig.get("todo"):
                lines.append(f"{later}{fault}.{sig['id']}: threshold {sig['threshold']} ({sig['basis']})")
    return lines


def snapshot_files(paths: list[str]) -> list[Path]:
    files: list[Path] = []
    for p in map(Path, paths):
        files += sorted(p.rglob("*.db")) if p.is_dir() else [p]
    return files


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("paths", nargs="*", help="snapshot files or folders")
    ap.add_argument("--todo", action="store_true", help="list the thresholds that are not calibrated yet")
    a = ap.parse_args(argv)
    if a.todo:
        print("\n".join(todo_signals()))
        return 0
    files = snapshot_files(a.paths or [str(Path("snapshots") / "recorded")])
    if not files:
        print("no snapshot files found")
        return 1
    bad = uncovered = 0
    for f in files:
        v = check_snapshot(f)
        uncovered += not v.covered
        bad += v.covered and not v.valid
        word = "valid" if v.valid else "INVALID" if v.covered else "NOT COVERED"
        tag = "" if v.rule_status == "frozen" else f"  [rule {v.rule_status}]"
        print(f"{v.scenario_id}  {word}  {' | '.join(v.reasons)}{tag}")
    print(f"checked {len(files)} snapshot(s), {bad} invalid, {uncovered} not covered")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
