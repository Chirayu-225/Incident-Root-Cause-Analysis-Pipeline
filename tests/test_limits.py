"""Provider logging, the wait cap, the scenario time limit and the token budget."""
import json
import time

import httpx
import pytest

from rca.agent.loop import run_agent
from rca.agent.schema import Action
from rca.backends.snapshot import SnapshotBackend
from rca.eval.baselines import llm_notools_baseline
from rca.llm.client import FakeLLM, LLMClient, LLMError, ScenarioTimeout

CALL = json.dumps({"action": "call_tool", "tool": "get_service_map", "args": {}})
FINAL = json.dumps({"action": "final", "report": {
    "root_cause_category": "queue_backlog", "component": "worker-service",
    "evidence": [{"call_id": "call_1", "field": "edges", "op": "contains", "value": "worker"}],
    "confidence": 0.5, "suggested_action": "Scale the worker."}})


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def ok(text, tokens=(10, 5)):
    return Resp(200, {"choices": [{"message": {"content": text}}],
                      "usage": {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}})


def client(tmp_path, monkeypatch, **extra):
    monkeypatch.setenv("KEY_A", "x")
    monkeypatch.setenv("KEY_B", "x")
    cfg = {"primary": {"provider": "pa", "base_url": "http://a", "model": "ma", "api_key_env": "KEY_A"},
           "fallback": {"provider": "pb", "base_url": "http://b", "model": "mb", "api_key_env": "KEY_B"},
           "cache_dir": str(tmp_path), "min_interval_s": 0, **extra}
    return LLMClient(cfg)


def test_fallback_is_logged_and_saved(tmp_path, monkeypatch, capsys):
    def post(url, **kw):
        return Resp(400, {"error": "bad"}) if url.startswith("http://a") else ok(CALL)
    monkeypatch.setattr(httpx, "post", post)
    _, meta = client(tmp_path, monkeypatch).complete([{"role": "user", "content": "hi"}], Action)
    err = capsys.readouterr().err
    assert "ERROR pa:ma failed" in err and "falling back to pb:mb" in err and "call ok: pb:mb" in err
    assert meta["provider"] == "pb" and "pa" in meta["fallback_from"]


def test_long_wait_switches_provider_without_sleeping(tmp_path, monkeypatch):
    slept = []
    monkeypatch.setattr(time, "sleep", slept.append)

    def post(url, **kw):
        return Resp(429, headers={"retry-after": "900"}) if url.startswith("http://a") else ok(CALL)
    monkeypatch.setattr(httpx, "post", post)
    _, meta = client(tmp_path, monkeypatch, max_wait_s=60).complete([{"role": "user", "content": "hi"}], Action)
    assert meta["provider"] == "pb" and not slept


def test_all_providers_failing_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(400, {"error": "bad"}))
    with pytest.raises(LLMError):
        client(tmp_path, monkeypatch).complete([{"role": "user", "content": "hi"}], Action)


def test_deadline_stops_calls(tmp_path, monkeypatch):
    c = client(tmp_path, monkeypatch)
    c.deadline = time.time() - 1
    with pytest.raises(ScenarioTimeout):
        c.complete([{"role": "user", "content": "hi"}], Action)


def test_deadline_stops_a_wait(tmp_path, monkeypatch):
    monkeypatch.setattr(httpx, "post", lambda url, **kw: Resp(503, headers={"retry-after": "30"}))
    c = client(tmp_path, monkeypatch, max_wait_s=60)
    c.start_scenario(5)  # a 30 s wait does not fit in 5 s
    with pytest.raises(ScenarioTimeout):
        c.complete([{"role": "user", "content": "hi"}], Action)


class TimingOut:
    def complete(self, messages, model_cls):
        raise ScenarioTimeout("scenario time limit reached")


def test_agent_marks_timeout(samples):
    out = run_agent(SnapshotBackend(samples["sample_02"]), TimingOut())
    assert out["status"] == "timeout" and out["report"] is None and "timeout" in out["error"]


def test_baseline_marks_timeout(samples):
    out = llm_notools_baseline(SnapshotBackend(samples["sample_02"]), TimingOut())
    assert out["status"] == "timeout" and out["report"] is None


def test_agent_stops_over_token_budget(samples):
    llm = FakeLLM([CALL, CALL, CALL, FINAL], tokens=600)
    out = run_agent(SnapshotBackend(samples["sample_02"]), llm, token_budget=1000)
    assert out["status"] == "budget" and out["report"] is None and out["steps"] == 1
    assert "token budget" in out["error"] and len(llm.seen) == 2


def test_agent_within_budget_and_usage_log(samples):
    out = run_agent(SnapshotBackend(samples["sample_02"]), FakeLLM([CALL, FINAL], tokens=100), token_budget=1000)
    assert out["status"] == "ok" and out["report"]
    assert [e["provider"] for e in out["usage"]["log"]] == ["fake", "fake"]
