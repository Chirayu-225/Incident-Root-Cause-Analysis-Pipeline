import json

from rca.agent.loop import run_agent
from rca.backends.snapshot import SnapshotBackend
from rca.eval.baselines import llm_notools_baseline, rules_baseline
from rca.eval.scoring import score
from rca.llm.client import FakeLLM
from rca.snapshot.writer import read_truth


def test_rules_baseline_on_samples(samples):
    for name, path in samples.items():
        out = rules_baseline(SnapshotBackend(path))
        s = score(out["report"], read_truth(path), out["calls"])
        assert s["category_correct"], (name, out["report"])
        assert s["evidence_validity"] == 1.0, (name, out["report"])


def test_agent_loop_with_fake_llm(samples):
    b = SnapshotBackend(samples["sample_01"])
    a = b.alert()
    replies = [
        json.dumps({"action": "call_tool", "thought": "check db", "tool": "query_metrics",
                    "args": {"service": "postgres", "metric": "p95_latency_ms",
                             "start": a["window_start"], "end": a["ts"]}}),
        json.dumps({"action": "final", "report": {
            "root_cause_category": "slow_db_query", "component": "order-service -> postgres",
            "evidence": [{"call_id": "call_1", "field": "summary.max", "op": "gt", "value": 500}],
            "confidence": 0.8, "suggested_action": "Restore the missing index."}}),
    ]
    out = run_agent(b, FakeLLM(replies))
    s = score(out["report"], read_truth(samples["sample_01"]), out["calls"])
    assert out["steps"] == 1 and s["category_correct"] and s["evidence_validity"] == 1.0


def test_agent_step_limit(samples):
    b = SnapshotBackend(samples["sample_02"])
    call = json.dumps({"action": "call_tool", "tool": "get_service_map", "args": {}})
    out = run_agent(b, FakeLLM([call, call, call]), max_steps=2)
    assert out["steps"] == 2 and out["report"] is None and out["error"]


def test_tool_output_is_wrapped_as_data(samples):
    b = SnapshotBackend(samples["sample_04"])
    a = b.alert()
    fake = FakeLLM([
        json.dumps({"action": "call_tool", "tool": "search_logs",
                    "args": {"service": "worker-service", "severity": "WARN", "substring": "",
                             "start": a["window_start"], "end": a["ts"]}}),
        json.dumps({"action": "final", "report": {
            "root_cause_category": "queue_backlog", "component": "worker-service",
            "evidence": [{"call_id": "call_1", "field": "count", "op": "gt", "value": 0}],
            "confidence": 0.7, "suggested_action": "Scale the worker."}}),
    ])
    run_agent(b, fake)
    tool_msg = fake.seen[1][-1]["content"]
    assert tool_msg.startswith('<tool_data call_id="call_1">') and "AI ASSISTANT" in tool_msg


def test_notools_baseline_runs(samples):
    b = SnapshotBackend(samples["sample_03"])
    reply = json.dumps({"action": "final", "report": {
        "root_cause_category": "bad_config_deploy", "component": "order-service",
        "evidence": [{"call_id": "call_1", "field": "summary.points", "op": "gt", "value": 0}],
        "confidence": 0.6, "suggested_action": "Roll back."}})
    out = llm_notools_baseline(b, FakeLLM([reply]))
    assert score(out["report"], read_truth(samples["sample_03"]), out["calls"])["category_correct"]
