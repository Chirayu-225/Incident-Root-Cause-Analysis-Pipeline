"""The per-run trace file and the no-fallback option."""
import json
import time

import httpx
import pytest

import rca.eval.runner as runner
from rca.agent.schema import Action
from rca.eval.runner import run
from rca.eval.trace import trace_path
from rca.llm.client import LLMClient, LLMError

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


def ok(text, tokens=(10, 5), cached=None):
    usage = {"prompt_tokens": tokens[0], "completion_tokens": tokens[1]}
    if cached is not None:
        usage["prompt_tokens_details"] = {"cached_tokens": cached}
    return Resp(200, {"choices": [{"message": {"content": text}}], "usage": usage})


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("KEY_A", "x")
    monkeypatch.setenv("KEY_B", "x")
    monkeypatch.setattr(time, "sleep", lambda s: None)
    return {"primary": {"provider": "pa", "base_url": "http://a", "model": "ma", "api_key_env": "KEY_A"},
            "fallback": {"provider": "pb", "base_url": "http://b", "model": "mb", "api_key_env": "KEY_B"},
            "cache_dir": str(tmp_path / "cache"), "min_interval_s": 0}


@pytest.fixture
def snaps(make_snapshot, tmp_path):
    folder = tmp_path / "snaps"
    folder.mkdir()
    make_snapshot("good").replace(folder / "good.db")
    return folder


def use_client(monkeypatch, cfg):
    monkeypatch.setattr(runner, "load_env", lambda: None)  # never read the real .env in a test
    monkeypatch.setattr(runner, "LLMClient", lambda **kw: LLMClient(cfg, **kw))


def test_agent_run_writes_a_trace_with_every_request(snaps, tmp_path, cfg, monkeypatch):
    replies = iter([ok(CALL, (10, 5), cached=0), ok(FINAL, (30, 8), cached=7)])
    monkeypatch.setattr(httpx, "post", lambda url, **kw: next(replies))
    use_client(monkeypatch, cfg)
    out = tmp_path / "out"
    rows = run("agent", snaps, "all", 1, out)
    assert rows[0]["status"] == "ok" and rows[0]["configured_providers"] == ["pa:ma", "pb:mb"]
    t = json.loads((out / "traces" / "agent" / "good.json").read_text(encoding="utf-8"))
    assert t["final"]["status"] == "ok" and t["final"]["report"]["root_cause_category"] == "queue_backlog"
    assert t["truth"]["fault_type"] == "queue_backlog" and t["no_fallback"] is False
    first, second = t["requests"]
    assert (first["provider"], first["model"], first["http_status"]) == ("pa", "ma", 200)
    assert (first["prompt_tokens"], first["completion_tokens"], first["cached_tokens"]) == (10, 5, 0)
    assert first["tool"] == "get_service_map" and first["tool_args"] == {} and first["step"] == 1
    assert first["tool_result_as_sent"].startswith('<tool_data call_id="call_1">')
    assert first["raw_reply"] == CALL and first["parsed_reply"]["action"] == "call_tool"
    assert [m["role"] for m in first["messages"]] == ["system", "user"]
    assert second["cached_tokens"] == 7 and second["step"] == 2 and second["tool"] is None
    assert second["parsed_reply"]["action"] == "final" and len(second["messages"]) == 4
    assert second["messages"][-1]["content"] == first["tool_result_as_sent"]  # exactly what the model was shown
    assert t["tool_calls_raw"][0]["call_id"] == "call_1"


def test_trace_records_status_wait_and_repair_retry(cfg, monkeypatch):
    replies = iter([Resp(429, headers={"retry-after": "3"}), ok("not json"), ok(CALL)])
    monkeypatch.setattr(httpx, "post", lambda url, **kw: next(replies))
    c = LLMClient(cfg)
    c.complete([{"role": "user", "content": "hi"}], Action)
    statuses = [(e["status"], e["waited_s"]) for e in c.trace]
    assert statuses == [(429, 3.0), (200, 0), (200, 0)]
    assert c.trace[1]["parse_error"] and c.trace[1]["parsed"] is None and c.trace[2]["parsed"]["tool"]
    assert c.trace[2]["messages"][-1]["content"].startswith("That reply is invalid")


def test_a_later_run_gets_its_own_trace_file(tmp_path):
    assert trace_path(tmp_path, "s", 0).name == "s.json"
    assert trace_path(tmp_path, "s", 2).name == "s.run2.json"


def test_no_fallback_never_calls_the_fallback(cfg, monkeypatch):
    urls = []

    def post(url, **kw):
        urls.append(url)
        return Resp(400, {"error": "bad"})
    monkeypatch.setattr(httpx, "post", post)
    c = LLMClient(cfg, no_fallback=True)
    assert [p["provider"] for p in c.providers] == ["pa"]
    with pytest.raises(LLMError):
        c.complete([{"role": "user", "content": "hi"}], Action)
    assert urls and all(u.startswith("http://a") for u in urls) and "HTTP 400" in c.provider_failed


def test_no_fallback_env_var(cfg, monkeypatch):
    monkeypatch.setenv("RCA_NO_FALLBACK", "1")
    assert len(LLMClient(cfg).providers) == 1
    monkeypatch.setenv("RCA_NO_FALLBACK", "0")
    assert len(LLMClient(cfg).providers) == 2
    assert len(LLMClient(cfg, no_fallback=True).providers) == 1  # the argument wins over the env var


def groq_down(url, **kw):
    return Resp(400, {"error": "bad"}) if url.startswith("http://a") else ok(FINAL)


def test_runner_marks_provider_failed_and_does_not_retry_on_the_fallback(snaps, tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(httpx, "post", groq_down)
    use_client(monkeypatch, cfg)
    rows = run("agent", snaps, "all", 1, tmp_path / "out", no_fallback=True)
    r = rows[0]
    assert r["status"] == "provider_failed" and "pa:" in r["error"] and r["report"] is None
    assert r["no_fallback"] is True and r["configured_providers"] == ["pa:ma"] and r["models"] == []
    t = json.loads((tmp_path / "out" / "traces" / "agent" / "good.json").read_text(encoding="utf-8"))
    assert {e["provider"] for e in t["requests"]} == {"pa"} and t["final"]["status"] == "provider_failed"
    assert t["requests"][0]["http_status"] == 400 and "bad" in t["requests"][0]["error"]


def test_runner_default_still_falls_back(snaps, tmp_path, cfg, monkeypatch):
    monkeypatch.setattr(httpx, "post", groq_down)
    use_client(monkeypatch, cfg)
    r = run("agent", snaps, "all", 1, tmp_path / "out")[0]
    assert r["fallback_used"] is True and r["models"] == ["pb:mb"] and r["no_fallback"] is False
