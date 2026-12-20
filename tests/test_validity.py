"""The validity rule on small fake snapshots. No Docker, no network."""
import ast
import copy
import sqlite3
import subprocess
import sys

import pytest

from rca.catalog import catalog
from rca.config import ROOT
from rca.validity import check_snapshot, main, todo_signals


def test_clear_symptom_and_alert_is_valid(make_snapshot):
    v = check_snapshot(make_snapshot("ok"))
    assert v.valid, v.reasons
    assert v.measured["queue"]["passed"] and v.measured["queue"]["observed"] > 20


def test_no_alert_is_invalid(make_snapshot):
    v = check_snapshot(make_snapshot("no_alert", alert=False))
    assert not v.valid and any("no alert" in r for r in v.reasons)


def test_alert_without_symptom_is_invalid(make_snapshot):
    v = check_snapshot(make_snapshot("flat", symptom=False))
    assert not v.valid
    assert any("no signal moved" in r for r in v.reasons)
    assert not any(m["passed"] for m in v.measured.values())


@pytest.mark.parametrize("after", [10, 600])
def test_alert_outside_the_fault_window_is_invalid(make_snapshot, after):
    v = check_snapshot(make_snapshot("late", alert_after=after))
    assert not v.valid and any("fault window" in r for r in v.reasons)


def test_wrong_alert_text_is_invalid(make_snapshot):
    v = check_snapshot(make_snapshot("wrong", alert_text="error rate of api-service above 20%"))
    assert not v.valid and any("does not match" in r for r in v.reasons)


def test_snapshot_without_fault_start_is_invalid(make_snapshot):
    v = check_snapshot(make_snapshot("old", fault_start_ts=False))
    assert not v.valid and any("fault_start_ts" in r for r in v.reasons)


def test_scenario_id_from_the_list_is_used(make_snapshot):
    # queue_backlog_v3 is worker-service at strength 0.4; the catalog alert for it is the same text
    assert check_snapshot(make_snapshot("v3", scenario_id="queue_backlog_v3")).valid


def test_log_signal_can_make_a_scenario_valid(make_snapshot):
    v = check_snapshot(make_snapshot("logs", kind="logs"))
    assert v.valid and v.measured["bug_log"]["passed"]
    assert not check_snapshot(make_snapshot("logs_flat", kind="logs", symptom=False)).valid


def test_span_signal_can_make_a_scenario_valid(make_snapshot):
    v = check_snapshot(make_snapshot("spans", kind="spans"))
    assert v.valid and v.measured["api_span_p95"]["passed"]
    assert not check_snapshot(make_snapshot("spans_flat", kind="spans", symptom=False)).valid


def add_rates(path, *, requests, fault_errors=0.5):
    """Add order-service request_rate (optional) and an error_rate that only exists in the fault window."""
    conn = sqlite3.connect(path)
    insert = "INSERT INTO metrics (ts, service, metric, value) VALUES (?, 'order-service', ?, ?)"
    t0 = 1_765_000_000 // 15 * 15
    fault_at = t0 + 600  # the same times as make_snapshot
    for t in range(t0, fault_at + 181, 15):
        if requests:
            conn.execute(insert, (t, "request_rate", 20))
        if fault_errors is not None and t >= fault_at + 60:
            conn.execute(insert, (t, "error_rate", fault_errors))
    conn.commit()
    conn.close()
    return path


def test_missing_error_rate_counts_as_zero_when_there_are_requests(make_snapshot):
    m = check_snapshot(add_rates(make_snapshot("errors", kind="logs"), requests=True)).measured["order_errors"]
    assert m["passed"] and m["baseline"] == 0 and m["observed"] == 0.5


def test_no_errors_at_all_is_zero_and_does_not_pass(make_snapshot):
    path = add_rates(make_snapshot("no_errors", kind="logs"), requests=True, fault_errors=None)
    m = check_snapshot(path).measured["order_errors"]
    assert not m["passed"] and m["baseline"] == 0 and m["observed"] == 0


def test_telemetry_gap_is_still_not_enough_data(make_snapshot):
    m = check_snapshot(add_rates(make_snapshot("gap", kind="logs"), requests=False)).measured["order_errors"]
    assert not m["passed"] and "not enough data" in m["note"]


@pytest.mark.parametrize("baseline_lines, passed", [(20, True), (40, False)])
def test_log_rate_ratio_with_a_non_zero_baseline(make_snapshot, baseline_lines, passed):
    # 26 lines in the 180 s fault window against 20 or 40 in the 540 s baseline: 3.9 or 1.95 times the baseline rate
    path = make_snapshot("noisy_logs", kind="logs")
    fault_at = 1_765_000_000 // 15 * 15 + 600  # the same times as make_snapshot
    conn = sqlite3.connect(path)
    insert = "INSERT INTO logs (ts, service, severity, message) VALUES (?, 'order-service', 'ERROR', 'KeyError')"
    conn.executemany(insert, [(fault_at - 10 * (n + 1),) for n in range(baseline_lines)])
    conn.commit()
    conn.close()
    m = check_snapshot(path).measured["bug_log"]
    assert m["baseline"] == baseline_lines and m["observed"] == 26
    assert m["observed"] >= m["threshold"] and m["passed"] is passed  # only the rate decides


def test_a_fault_outside_the_frozen_rule_is_not_covered(make_snapshot, set_fault):
    path = set_fault(make_snapshot("other"), "cpu_saturation")
    v = check_snapshot(path)
    assert not v.covered and not v.valid and v.measured == {}
    assert v.reasons == ["cpu_saturation is not covered by the frozen rule (version 1)"]
    assert check_snapshot(make_snapshot("flat", symptom=False)).covered  # a covered fault is still judged
    draft = copy.deepcopy(catalog())
    draft["validity"]["status"] = "draft"
    assert check_snapshot(path, draft).covered  # a draft rule judges every fault


def test_not_covered_does_not_change_the_exit_code(make_snapshot, set_fault, capsys):
    path = set_fault(make_snapshot("other"), "cpu_saturation")
    assert main([str(path)]) == 0
    out = capsys.readouterr().out
    assert "other  NOT COVERED" in out and "0 invalid, 1 not covered" in out
    make_snapshot("bad", symptom=False)
    assert main([str(path.parent)]) == 1


def test_every_covered_fault_is_fully_calibrated():
    cat = catalog()
    cfg = cat["validity"]
    assert cfg["status"] == "frozen" and cfg["covers"]
    for fault in cfg["covers"]:
        spec = cat["faults"][fault]
        assert spec["symptom"]["signals"], fault
        for sig in spec["symptom"]["signals"]:
            name = f"{fault}.{sig['id']}"
            assert not sig.get("todo") and sig["basis"] in ("alert", "measured"), name
            if isinstance(sig["threshold"], dict):
                assert set(sig["threshold"]) == set(spec["strengths"]), name


def test_todo_list_labels_accepted_settings_and_later_faults():
    todo = todo_signals()
    assert "accepted, not calibrated: validity.log_rate_ratio: 3" in todo
    assert any(line.startswith("later version: cpu_saturation.cpu") for line in todo)
    assert all(line.startswith(("accepted, not calibrated: ", "later version: ")) for line in todo)


def test_command_line_exit_code_and_lines(make_snapshot, capsys):
    good = make_snapshot("good")
    make_snapshot("bad", symptom=False)
    assert main([str(good)]) == 0
    assert main([str(good.parent)]) == 1  # a folder with one invalid snapshot
    out = capsys.readouterr().out
    assert "good  valid" in out and "bad  INVALID" in out and "1 invalid" in out


def test_todo_list_names_every_unmeasured_threshold():
    todo = "\n".join(todo_signals())
    assert ("db_pool_exhausted.pool_in_use" in todo and "cache_stampede.hit_rate" in todo
            and "validity.alert_slack_s" in todo)
    assert "queue_backlog.queue" not in todo and "slow_db_query.db_p95" not in todo  # measured on tune recordings
    assert "slow_db_query.api_p95" not in todo  # its threshold is the one in the alert text


def test_validity_uses_no_llm_client():
    banned = ("rca.llm", "httpx", "openai", "anthropic", "groq", "google")
    for module in ("rca/validity.py", "rca/catalog.py"):
        tree = ast.parse((ROOT / module).read_text(encoding="utf-8"))
        names = [n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
        names += [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
        assert not [n for n in names if n.startswith(banned)], (module, names)
    # and nothing it imports pulls one in
    code = ("import sys, rca.validity; "
            "bad = [m for m in sys.modules if m.split('.')[0] in ('httpx', 'openai', 'anthropic') "
            "or m.startswith('rca.llm')]; sys.exit(','.join(bad) or 0)")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr or done.returncode
