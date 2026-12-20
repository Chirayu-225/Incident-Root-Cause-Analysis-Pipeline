"""The per-scenario tables read result rows and never change how a row is scored. All rows here are fake."""
import copy
import json
import sys

from rca.eval import per_scenario
from rca.eval.per_scenario import load_rows, main, tables
from rca.eval.report import summarize


def row(sid, method="agent", run=0, cause=True, comp=True, status="ok", fault="queue_backlog", **extra):
    return {"scenario": sid, "fault_type": fault, "variation": "v3", "method": method, "run": run,
            "category_correct": cause, "component_correct": comp, "evidence_validity": 1.0, "steps": 1,
            "latency_s": 1.0, "error": None, "status": status, "usage": {}, "report": None, **extra}


def write(folder, rows):
    folder.mkdir(parents=True, exist_ok=True)
    for method in {r["method"] for r in rows}:
        (folder / f"{method}.jsonl").write_text(
            "\n".join(json.dumps(r) for r in rows if r["method"] == method) + "\n", encoding="utf-8")
    return folder


def table_lines(text):
    return [line for line in text.splitlines() if line.startswith("| ")]


def test_runs_correct_out_of_runs_scored_for_cause_and_component():
    rows = [row("s1", run=0), row("s1", run=1, cause=False), row("s1", run=2, comp=False),
            row("s1", "rules", cause=False), row("s1", "llm_notools", run=0), row("s1", "llm_notools", run=1)]
    lines = table_lines(tables(rows))
    assert lines[0] == ("| Scenario | Fault | rules cause | rules component | llm_notools cause "
                        "| llm_notools component | agent cause | agent component |")
    assert lines[1] == "| s1 | queue_backlog | 0/1 | 1/1 | 2/2 | 2/2 | 2/3 | 2/3 |"
    assert lines[2].startswith("| **All scenarios (pooled runs)** |  | 0/1 | 1/1 | 2/2 | 2/2 | 2/3 | 2/3 |")


def test_a_method_without_a_file_or_a_scored_run_is_a_dash(tmp_path):
    write(tmp_path, [row("s1"), row("s2", fault="memory_leak")])  # only agent.jsonl exists
    text = tables(load_rows([tmp_path]))
    assert "rules" not in text and "llm_notools" not in text
    write(tmp_path / "b", [row("s1", status="provider_failed"), row("s2", "rules", fault="memory_leak")])
    text = tables(load_rows([tmp_path / "b"]))
    assert "agent" not in text.split("Failed attempts")[0]  # no scored agent run anywhere: no agent columns
    assert "| s1 | queue_backlog | - | - |" in text and "| s2 | memory_leak | 1/1 | 1/1 |" in text


def test_a_failed_attempt_is_counted_and_a_later_scored_row_replaces_it(tmp_path):
    first = write(tmp_path / "a", [row("s1", status="provider_failed", cause=False, comp=False), row("s2")])
    second = write(tmp_path / "b", [row("s1")])
    text = tables(load_rows([first, second]))
    assert "| s1 | queue_backlog | 1/1 | 1/1 |" in text and "| s1 | queue_backlog | 1 | 0 | 0 |" in text
    assert "| **Total** |  | 1 | 0 | 0 |" in text
    alone = tables(load_rows([first]))
    assert "| s1 | queue_backlog | - | - |" in alone  # a failed row is not scored and not counted as wrong


def test_timeout_is_scored_as_wrong_and_counted_and_model_mismatch_rows_are_counted():
    rows = [row("s1", run=0), row("s1", run=1, cause=False, comp=False, status="timeout"),
            row("s1", run=2, status="model_mismatch", answered_models=["other"], model_mismatch=True),
            row("s2", model_mismatch=True)]  # the flag alone counts too
    text = tables(rows)
    assert "| s1 | queue_backlog | 2/3 | 2/3 |" in text  # the timeout is a scored wrong run
    assert "| s1 | queue_backlog | 0 | 1 | 1 |" in text and "| s2 | queue_backlog | 0 | 0 | 1 |" in text
    assert "| **Total** |  | 0 | 1 | 2 |" in text


def test_invalid_and_not_covered_scenarios_are_listed_apart_and_not_scored():
    rows = [row("good"),
            row("bad", status="invalid", cause=False, comp=False, invalid_reasons=["no alert in the snapshot", "x|y"]),
            row("bad", "llm_notools", status="invalid", cause=False, comp=False,
                invalid_reasons=["no alert in the snapshot"]),
            row("other", status="not_covered", cause=False, comp=False, fault="cpu_saturation",
                invalid_reasons=["cpu_saturation is not covered by the frozen rule (version 1)"])]
    text = tables(rows)
    assert "Invalid or not covered by the validity rule (not scored): 2" in text
    assert "| bad | queue_backlog | invalid | no alert in the snapshot; x/y |" in text
    assert "| other | cpu_saturation | not_covered | cpu_saturation is not covered by the frozen rule" in text
    main_tables = text.split("Invalid or not covered")[0]
    assert "| bad |" not in main_tables and "| other |" not in main_tables and "| good |" in main_tables
    assert "llm_notools" not in main_tables  # the only llm_notools row was an invalid scenario


def test_scenarios_are_ordered_by_fault_then_id():
    rows = [row("b2", fault="queue_backlog"), row("a9", fault="slow_db_query"), row("a1", fault="queue_backlog")]
    first_cells = [line.split("|")[1].strip() for line in table_lines(tables(rows))[1:4]]
    assert first_cells == ["a1", "b2", "a9"]


def test_rows_without_a_status_field_count_as_ok():
    old = row("s1")
    del old["status"]
    assert "| s1 | queue_backlog | 1/1 | 1/1 |" in tables([old])


def test_the_tables_only_read_and_agree_with_the_report_on_what_is_scored():
    statuses = ["ok", "timeout", "error", "model_mismatch", "provider_failed", "budget_stop", "invalid", "not_covered"]
    rows = [row(f"s{i}", status=st, cause=(i % 2 == 0)) for i, st in enumerate(statuses)]
    before = copy.deepcopy(rows)
    text = tables(rows)
    assert rows == before  # no row was changed
    scored_runs = [r for r in rows if r["status"] not in ("provider_failed", "budget_stop", "invalid", "not_covered")]
    report = summarize(rows)
    assert f"Scenarios: {len(scored_runs)} scored" in report
    pooled = next(line for line in table_lines(text) if "All scenarios" in line)
    assert pooled.split("|")[3].strip().endswith(f"/{len(scored_runs)}")
    assert f"{sum(r['category_correct'] for r in scored_runs)}/{len(scored_runs)}" in pooled


def test_command_line_reads_one_or_more_folders(tmp_path, monkeypatch, capsys):
    one = write(tmp_path / "one", [row("s1", "rules"), row("s1", "agent", status="provider_failed")])
    two = write(tmp_path / "two", [row("s1", "agent", run=0)])
    monkeypatch.setattr(sys, "argv", ["per_scenario", "--results", str(one), str(two)])
    main()
    out = capsys.readouterr().out
    assert "| s1 | queue_backlog | 1/1 | 1/1 | 1/1 | 1/1 |" in out and "| s1 | queue_backlog | 1 | 0 | 0 |" in out
    assert per_scenario.METHODS == ("rules", "llm_notools", "agent")
