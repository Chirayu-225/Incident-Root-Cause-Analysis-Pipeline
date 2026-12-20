"""Invalid scenarios are not scored, but the report lists them with the reason and the count."""
import json

from rca.eval.report import summarize
from rca.eval.runner import run


def row(sid, status="ok", correct=True, reasons=None, method="rules"):
    return {"scenario": sid, "fault_type": "queue_backlog", "variation": "v", "method": method, "run": 0,
            "category_correct": correct, "component_correct": correct, "evidence_validity": 1.0, "steps": 1,
            "latency_s": 0.1, "error": None, "status": status, "invalid_reasons": reasons,
            "usage": {}, "report": None}


def test_report_counts_and_lists_invalid_scenarios():
    rows = [row("a"), row("b", correct=False),
            row("c", "invalid", False, ["no alert in the snapshot"]),
            row("d", "invalid", False, ["no signal moved clearly from the baseline", "queue: 3 vs 3"])]
    text = summarize(rows)
    assert "Invalid scenarios: 2" in text
    assert "| c | queue_backlog | no alert in the snapshot |" in text
    assert "no signal moved clearly from the baseline; queue: 3 vs 3" in text
    assert "Scenarios: 2 scored, 2 invalid (not scored)" in text
    assert "| rules | 2 | 50% " in text  # accuracy counts only the 2 scored scenarios


def test_report_with_no_invalid_scenarios_says_zero():
    text = summarize([row("a")])
    assert "Scenarios: 1 scored, 0 invalid (not scored)" in text and "Invalid scenarios:" not in text


def test_same_invalid_scenario_from_two_methods_is_counted_once():
    rows = [row("c", "invalid", False, ["x"], method="rules"), row("c", "invalid", False, ["x"], method="agent")]
    assert "Invalid scenarios: 1" in summarize(rows)


def test_report_lists_not_covered_scenarios_apart_from_invalid_ones():
    rows = [row("a"), row("c", "invalid", False, ["no alert in the snapshot"]),
            row("d", "not_covered", False, ["cpu_saturation is not covered by the frozen rule (version 1)"])]
    text = summarize(rows)
    assert "Scenarios: 1 scored, 1 invalid (not scored), 1 not covered by the validity rule (not scored)" in text
    assert "Invalid scenarios: 1" in text and "Scenarios not covered by the validity rule: 1" in text
    assert "| d | queue_backlog | cpu_saturation is not covered by the frozen rule (version 1) |" in text
    assert "| rules | 1 | 100% " in text  # accuracy counts only the scored scenario


def test_runner_does_not_score_a_fault_the_rule_does_not_cover(make_snapshot, set_fault, tmp_path):
    folder = tmp_path / "snaps"
    folder.mkdir()
    make_snapshot("good").replace(folder / "good.db")
    set_fault(make_snapshot("other"), "cpu_saturation").replace(folder / "other.db")
    rows = run("rules", folder, "all", 1, tmp_path / "out")
    assert {r["scenario"]: r["status"] for r in rows} == {"good": "ok", "other": "not_covered"}
    other = next(r for r in rows if r["scenario"] == "other")
    assert other["report"] is None and other["steps"] == 0 and "not covered" in other["invalid_reasons"][0]


def test_runner_skips_invalid_snapshots_and_keeps_them_in_the_file(make_snapshot, tmp_path):
    folder = tmp_path / "snaps"
    folder.mkdir()
    for name, kw in {"good": {}, "no_alert": {"alert": False}, "no_symptom": {"symptom": False}}.items():
        make_snapshot(name, **kw).replace(folder / f"{name}.db")
    out = tmp_path / "out"
    rows = run("rules", folder, "all", 1, out)
    assert {r["scenario"]: r["status"] for r in rows} == {"good": "ok", "no_alert": "invalid", "no_symptom": "invalid"}
    saved = [json.loads(line) for line in (out / "rules.jsonl").read_text(encoding="utf-8").splitlines()]
    assert len(saved) == 3
    bad = next(r for r in saved if r["scenario"] == "no_alert")
    assert bad["report"] is None and bad["steps"] == 0 and "no alert" in bad["invalid_reasons"][0]
    text = summarize(rows)
    assert "Invalid scenarios: 2" in text and "| rules | 1 |" in text


def test_provider_failures_and_request_caps_are_listed_but_not_scored():
    rows = [row("a"), row("b", correct=False), row("c", "provider_failed", False), row("d", "budget_stop", False)]
    text = summarize(rows)
    assert "The provider failed (provider_failed, not scored): 1 run(s): c" in text
    assert "Stopped at a request cap (budget_stop, not scored): 1 run(s): d" in text
    assert "| rules | 2 | 50% " in text and "Scenarios: 2 scored" in text
    assert "| queue_backlog | 1/2 |" in text


def test_report_without_provider_failures_does_not_mention_them():
    assert "provider_failed" not in summarize([row("a")])
