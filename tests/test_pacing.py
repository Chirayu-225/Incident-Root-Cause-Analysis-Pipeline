"""Pacing, the daily guard, request caps and model_mismatch. The clock and all replies are fake."""
import json
from datetime import datetime

import httpx
import pytest

import rca.eval.runner as runner
from rca.agent.schema import Action
from rca.config import settings
from rca.eval.report import summarize
from rca.eval.runner import run
from rca.llm.client import BudgetStop, LLMClient, LLMError, ScenarioTimeout
from rca.llm.limits import PACIFIC, DailyUsage, Pacer

CALL = json.dumps({"action": "call_tool", "tool": "get_service_map", "args": {}})
FINAL = json.dumps({"action": "final", "report": {
    "root_cause_category": "queue_backlog", "component": "worker-service",
    "evidence": [{"call_id": "call_1", "field": "edges", "op": "contains", "value": "worker"}],
    "confidence": 0.5, "suggested_action": "Scale the worker."}})
NOON = datetime(2026, 1, 15, 12, 0, tzinfo=PACIFIC).timestamp()


class Clock:
    def __init__(self):
        self.now, self.slept = NOON, []

    def time(self):
        return self.now

    def sleep(self, s):
        self.slept.append(s)
        self.now += s


class Resp:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body


def ok(text=CALL, prompt=10, model="ma"):
    return Resp(200, {"model": model, "choices": [{"message": {"content": text}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": prompt, "completion_tokens": 5}})


@pytest.fixture
def clock(monkeypatch):
    c = Clock()
    monkeypatch.setattr("time.time", c.time)
    monkeypatch.setattr("time.sleep", c.sleep)
    return c


@pytest.fixture
def cfg(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("KEY_A", "x")
    monkeypatch.setenv("KEY_B", "x")
    models = {"ma": {"rpm": 100, "tpm": 1_000_000, "rpd": 100}, "ma2": {"rpm": 5, "tpm": 1000, "rpd": 20}}
    return {"primary": {"provider": "pa", "model": "ma"},
            "providers": {"pa": {"base_url": "http://a", "api_key_env": "KEY_A", "models": models},
                          "pb": {"base_url": "http://b", "api_key_env": "KEY_B",
                                 "models": {"mb": {"rpm": 10, "tpm": 1000, "rpd": 50}}}},
            "cache_dir": str(tmp_path / "cache" / "llm"), "usage_file": str(tmp_path / "cache" / "usage.json"),
            "min_interval_s": 0}


@pytest.fixture
def snaps(make_snapshot, tmp_path):
    folder = tmp_path / "snaps"
    folder.mkdir()
    make_snapshot("good").replace(folder / "good.db")
    return folder


def use_client(monkeypatch, cfg):
    made = []

    def build(**kw):
        made.append(LLMClient(cfg, **kw))
        return made[-1]
    monkeypatch.setattr(runner, "load_env", lambda: None)  # never read the real .env in a test
    monkeypatch.setattr(runner, "LLMClient", build)
    return made


def replies(monkeypatch, *items, default=None):
    """Answer with the items in order, then with `default`. Returns the list of (url, payload) requests."""
    queue, seen = list(items), []

    def post(url, json=None, **kw):
        seen.append((url, json))
        return queue.pop(0) if queue else default
    monkeypatch.setattr(httpx, "post", post)
    return seen


def ask(client, n):
    return client.complete([{"role": "user", "content": f"question {n}"}], Action)


# ---------- pacing ----------
def test_rpm_margin_holds_the_next_request(cfg, clock, monkeypatch):
    replies(monkeypatch, default=ok())
    c = LLMClient(cfg, provider="pa", model="ma2")  # rpm 5, 20% margin: 4 per minute
    for n in range(4):
        ask(c, n)
    assert clock.slept == []
    ask(c, 4)
    assert clock.slept == [60.0] and c.trace[-1]["interval_wait_s"] == 60.0


def test_tpm_margin_uses_the_real_tokens_from_the_reply(cfg, clock, monkeypatch):
    replies(monkeypatch, ok(prompt=790), default=ok(prompt=10))
    c = LLMClient(cfg, provider="pa", model="ma2")  # tpm 1000, 20% margin: 800 per minute
    ask(c, 0)  # estimated at a few tokens, really 790
    assert c.trace[0]["estimated_tokens"] < 10 and clock.slept == []
    clock.now += 20
    ask(c, 1)
    assert clock.slept == [40.0]  # the first request leaves the window 60 s after it was sent


def test_pacer_estimate_learns_the_ratio():
    p = Pacer(10, 1000)
    msgs = [{"role": "user", "content": "x" * 100}]
    assert p.estimate(msgs) == 40
    p.correct(p.sent(40), msgs, 25)
    assert p.estimate(msgs) == 25


def test_pacer_frees_only_as_many_requests_as_needed(clock):
    p = Pacer(100, 1000)
    p.sent(500)
    clock.now += 10
    p.sent(300)
    assert p.wait_needed(400) == 50.0  # the first one leaving is enough
    assert p.wait_needed(600) == 60.0  # this one needs both to leave


def test_an_oversized_request_waits_for_an_empty_window(clock):
    p = Pacer(100, 1000)
    assert p.wait_needed(5000) == 0
    p.sent(10)
    assert p.wait_needed(5000) == 60.0


@pytest.mark.parametrize("response, expected", [
    (Resp(429, headers={"retry-after": "7"}), 7.0),
    (Resp(429, {"error": {"details": [{"retryDelay": "13.5s"}]}}), 13.5),  # Gemini puts it in the body
    (Resp(429), 2),
])
def test_429_waits_as_long_as_the_reply_asks(cfg, clock, monkeypatch, response, expected):
    replies(monkeypatch, response, ok())
    c = LLMClient(cfg)
    ask(c, 0)
    assert clock.slept == [expected] and [e["status"] for e in c.trace] == [429, 200]


# ---------- retries ----------
def test_5xx_is_retried_up_to_six_attempts_with_growing_waits(cfg, clock, monkeypatch):
    seen = replies(monkeypatch, *[Resp(503)] * 5, ok())
    c = LLMClient(cfg)
    ask(c, 0)
    assert clock.slept == [5, 10, 20, 40, 60] and len(seen) == 6
    assert [e["status"] for e in c.trace] == [503] * 5 + [200]
    assert [e["waited_s"] for e in c.trace[:5]] == [5, 10, 20, 40, 60]
    assert c.daily_left() == 94  # every attempt counts as a request
    assert ask(c, 0)[1]["cached"] and len(seen) == 6  # the reply is cached as before


def test_a_sixth_5xx_ends_the_call_without_a_last_wait(cfg, clock, monkeypatch):
    seen = replies(monkeypatch, default=Resp(503))
    c = LLMClient(cfg)
    with pytest.raises(LLMError, match=r"gave up after retries \(HTTP 503\)"):
        ask(c, 0)
    assert len(seen) == 6 and clock.slept == [5, 10, 20, 40, 60]
    assert not list(c.cache_dir.glob("*.json"))  # a failure is never cached


def test_a_5xx_retry_after_still_wins_but_the_60_s_cap_stays(cfg, clock, monkeypatch):
    replies(monkeypatch, Resp(503, headers={"retry-after": "7"}), ok())
    ask(LLMClient(cfg), 0)
    assert clock.slept == [7.0]
    seen = replies(monkeypatch, default=Resp(503, headers={"retry-after": "90"}))
    with pytest.raises(LLMError, match="over the 60 s cap"):
        ask(LLMClient(cfg), 1)
    assert len(seen) == 1


def test_429_and_network_errors_keep_four_attempts(cfg, clock, monkeypatch):
    seen = replies(monkeypatch, default=Resp(429))
    with pytest.raises(LLMError):
        ask(LLMClient(cfg), 0)
    assert len(seen) == 4 and clock.slept == [2, 4, 8]
    clock.slept.clear()
    calls = []

    def post(url, **kw):
        calls.append(url)
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(httpx, "post", post)
    with pytest.raises(LLMError, match="network error"):
        ask(LLMClient(cfg), 1)
    assert len(calls) == 4 and clock.slept == [1, 2, 4]


def test_the_scenario_time_limit_still_stops_the_longer_waits(cfg, clock, monkeypatch):
    # A wait after a network error is scenario time. The real waits are 1, 2 and 4 s, so the number of attempts is
    # raised here to reach a long one (32 s) and check that it stops at a 60 s limit.
    monkeypatch.setattr("rca.llm.client.OTHER_ATTEMPTS", 10)

    def post(url, **kw):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(httpx, "post", post)
    c = LLMClient(cfg)
    c.start_scenario(60)  # 1 + 2 + 4 + 8 + 16 = 31 s fit; the next wait, 32 s, does not fit in the 29 s left
    with pytest.raises(ScenarioTimeout):
        ask(c, 0)
    assert clock.slept == [1, 2, 4, 8, 16] and c.provider_waited == 0 and c.provider_failed is None


# ---------- waits for provider errors are not scenario time ----------
@pytest.mark.parametrize("failure, count, waited", [
    (Resp(503), 5, 135),                                 # 5 + 10 + 20 + 40 + 60
    (Resp(429, headers={"retry-after": "30"}), 3, 90),   # a 429 that names its wait
])
def test_provider_waits_do_not_count_toward_the_scenario_limit(cfg, clock, monkeypatch, failure, count, waited):
    replies(monkeypatch, *[failure] * count, ok())
    c = LLMClient(cfg)
    c.start_scenario(60)  # the waits alone are longer than the whole limit
    ask(c, 0)
    assert c.provider_waited == waited and sum(clock.slept) == waited
    assert c.deadline == NOON + 60 + waited


def test_pacing_waits_still_count_toward_the_scenario_limit(cfg, clock, monkeypatch):
    replies(monkeypatch, default=ok())
    c = LLMClient(cfg, provider="pa", model="ma2")  # rpm 5: the 5th request in a minute waits 60 s
    c.start_scenario(30)
    for n in range(4):
        ask(c, n)
    with pytest.raises(ScenarioTimeout):
        ask(c, 4)
    assert c.provider_waited == 0


def test_over_600_s_of_provider_waits_is_provider_failed_not_timeout(snaps, tmp_path, cfg, monkeypatch):
    one_busy_reply = [Resp(503)] * 5 + [ok(CALL)]  # every call waits 135 s, then succeeds
    seen = replies(monkeypatch, *one_busy_reply * 6, default=ok(FINAL))
    made = use_client(monkeypatch, cfg)
    r = run("agent", snaps, "all", 1, tmp_path / "out", timeout_s=300)[0]  # 600 s of waiting, 300 s limit
    assert r["status"] == "provider_failed" and "over 600 s" in r["error"] and r["report"] is None
    assert made[0].provider_waited > 600 and made[0].provider_failed
    assert len(seen) == 4 * 6 + 4  # 4 calls of 6 requests, then 4 failures in the 5th call (its 4th wait passes 600 s)
    assert "The provider failed" in summarize([r])


def test_a_timeout_for_any_other_reason_stays_a_timeout(snaps, tmp_path, cfg, monkeypatch, clock):
    def slow(url, **kw):  # the model is slow: this is scenario time
        clock.now += 200
        return ok(CALL)
    monkeypatch.setattr(httpx, "post", slow)
    use_client(monkeypatch, cfg)
    r = run("agent", snaps, "all", 1, tmp_path / "out", timeout_s=300)[0]
    assert r["status"] == "timeout" and "timeout" in r["error"]


def test_a_short_provider_wait_limit_can_be_set(cfg, clock, monkeypatch):
    cfg["max_provider_wait_s"] = 20
    replies(monkeypatch, default=Resp(503))
    c = LLMClient(cfg)
    with pytest.raises(LLMError, match="waited 35 s in total for provider errors"):
        ask(c, 0)
    assert clock.slept == [5, 10, 20] and c.provider_failed


# ---------- the daily count and guard ----------
def test_daily_count_resets_at_midnight_pacific(tmp_path, clock):
    d = DailyUsage(tmp_path / "usage.json")
    clock.now = datetime(2026, 1, 15, 23, 59, tzinfo=PACIFIC).timestamp()
    d.add("pa:ma")
    d.add("pa:ma")
    assert d.count("pa:ma") == 2 and d.count("pa:other") == 0
    clock.now += 120
    assert d.count("pa:ma") == 0
    assert json.loads((tmp_path / "usage.json").read_text()) == {"2026-01-15": {"pa:ma": 2}}


def test_every_attempt_is_counted_and_survives_a_new_client(cfg, monkeypatch):
    replies(monkeypatch, Resp(429), ok())
    ask(LLMClient(cfg), 0)
    c = LLMClient(cfg)
    assert c.daily_left() == 98
    ask(c, 0)  # answered from the disk cache: not a request
    assert c.daily_left() == 98 and c.trace[0]["cached"]


@pytest.mark.parametrize("used, runs_done", [(85, 1), (86, 0)])
def test_daily_guard_stops_before_a_scenario(snaps, tmp_path, cfg, monkeypatch, capsys, used, runs_done):
    seen = replies(monkeypatch, ok(CALL), default=ok(FINAL))
    for _ in range(used):
        DailyUsage(tmp_path / "cache" / "usage.json").add("pa:ma")
    use_client(monkeypatch, cfg)
    rows = run("agent", snaps, "all", 2, tmp_path / "out")
    left = {85: 13, 86: 14}[used]  # 15 left: one run of 2 requests starts; 14 left: none does
    assert len(rows) == runs_done and len(seen) == 2 * runs_done
    assert f"daily budget left: {left}\n" in capsys.readouterr().out


# ---------- request caps ----------
def test_run_cap_gives_budget_stop_and_is_not_scored(snaps, tmp_path, cfg, monkeypatch):
    seen = replies(monkeypatch, default=ok(CALL))
    made = use_client(monkeypatch, cfg)
    cfg["cache_dir"] = str(tmp_path / "c2")
    rows = run("agent", snaps, "all", 1, tmp_path / "out", request_cap=3)
    assert rows[0]["status"] == "budget_stop" and rows[0]["requests"] == len(seen) == 3
    assert made[0].provider_failed is None and rows[0]["steps"] == 3
    text = summarize(rows)
    assert "budget_stop, not scored): 1 run(s): good" in text and "Scenarios: 0 scored" in text


def test_total_cap_stops_the_next_run(snaps, tmp_path, cfg, monkeypatch, capsys):
    replies(monkeypatch, ok(CALL), default=ok(FINAL))
    use_client(monkeypatch, cfg)
    rows = run("agent", snaps, "all", 3, tmp_path / "out", total_cap=2)
    assert [r["status"] for r in rows] == ["ok"] and "request cap reached (2 in total)" in capsys.readouterr().out


def test_cap_counts_retries(cfg, monkeypatch):
    replies(monkeypatch, default=Resp(503))
    with pytest.raises(BudgetStop):
        ask(LLMClient(cfg, request_cap=2), 0)


# ---------- provider failure or model failure ----------
@pytest.mark.parametrize("reply, status, scored", [
    (Resp(503), "provider_failed", 0),  # the API failed: not the model's answer
    (ok("not json"), "error", 1),       # the model failed to follow the format twice: scored as wrong
])
def test_only_a_provider_failure_leaves_the_accuracy(snaps, tmp_path, cfg, monkeypatch, reply, status, scored):
    replies(monkeypatch, default=reply)
    use_client(monkeypatch, cfg)
    rows = run("agent", snaps, "all", 1, tmp_path / "out", no_fallback=True)
    text = summarize(rows)
    assert rows[0]["status"] == status and f"Scenarios: {scored} scored" in text
    assert ("The provider failed" in text) is (scored == 0)


@pytest.mark.parametrize("reply", [Resp(503), Resp(429), Resp(400, {"error": "bad"})])
def test_provider_errors_are_provider_failed_without_the_no_fallback_option(snaps, tmp_path, cfg, monkeypatch, reply):
    replies(monkeypatch, default=reply)
    use_client(monkeypatch, cfg)  # cfg has no fallback and the option is not passed
    r = run("agent", snaps, "all", 1, tmp_path / "out")[0]
    assert r["status"] == "provider_failed" and r["no_fallback"] is False and r["report"] is None


def test_a_timeout_after_retries_is_provider_failed(snaps, tmp_path, cfg, monkeypatch):
    def post(url, **kw):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(httpx, "post", post)
    use_client(monkeypatch, cfg)
    assert run("agent", snaps, "all", 1, tmp_path / "out")[0]["status"] == "provider_failed"


def test_two_invalid_replies_stay_a_model_failure_without_the_option(snaps, tmp_path, cfg, monkeypatch):
    replies(monkeypatch, default=ok("not json"))
    use_client(monkeypatch, cfg)
    r = run("agent", snaps, "all", 1, tmp_path / "out")[0]
    assert r["status"] == "error" and r["category_correct"] is False


def test_with_a_fallback_set_a_double_failure_is_not_provider_failed(snaps, tmp_path, cfg, monkeypatch):
    cfg["fallback"] = {"provider": "pb", "model": "mb"}
    replies(monkeypatch, default=Resp(503))
    use_client(monkeypatch, cfg)
    out = tmp_path / "out"  # both providers wait 135 s each: more than the default scenario limit of 300 s
    assert run("agent", snaps, "all", 1, out, timeout_s=3600)[0]["status"] == "error"


# ---------- the model that answered ----------
@pytest.mark.parametrize("answered, status, mismatch", [
    ("ma", "ok", False), ("models/ma", "ok", False), ("other-model", "model_mismatch", True)])
def test_result_and_trace_record_both_models(snaps, tmp_path, cfg, monkeypatch, answered, status, mismatch):
    replies(monkeypatch, ok(CALL, model=answered), ok(FINAL, model=answered))
    use_client(monkeypatch, cfg)
    r = run("agent", snaps, "all", 1, tmp_path / "out")[0]
    name = answered.removeprefix("models/")
    assert r["status"] == status and r["model_mismatch"] is mismatch
    assert r["configured_providers"] == ["pa:ma"] and r["answered_models"] == [name]
    t = json.loads((tmp_path / "out" / "traces" / "agent" / "good.json").read_text(encoding="utf-8"))
    assert [(e["model"], e["answered_model"]) for e in t["requests"]] == [("ma", name)] * 2
    assert t["final"]["model_mismatch"] is mismatch and t["final"]["answered_models"] == [name]
    assert ("WARNING model_mismatch" in summarize([r])) is mismatch


def test_the_answering_model_is_kept_in_the_disk_cache(cfg, monkeypatch):
    replies(monkeypatch, ok(model="other-model"))
    ask(LLMClient(cfg), 0)
    c = LLMClient(cfg)
    _, meta = ask(c, 0)
    assert meta["cached"] and meta["answered_model"] == c.trace[0]["answered_model"] == "other-model"


# ---------- repeat runs and the disk cache ----------
def test_each_run_number_has_its_own_cache_entry(cfg, monkeypatch):
    seen = replies(monkeypatch, default=ok())
    c = LLMClient(cfg)
    cached = []
    for run_i in (0, 1, 0, 1):
        c.start_scenario(None, run_i)
        cached.append(ask(c, "same")[1]["cached"])
    assert cached == [False, False, True, True] and len(seen) == 2
    assert seen[0] == seen[1]  # identical requests: the run number is never sent to the API


@pytest.mark.parametrize("method, calls", [("agent", 2), ("llm_notools", 1)])
def test_repeat_runs_are_independent_and_can_resume(snaps, tmp_path, cfg, monkeypatch, method, calls):
    script = [ok(CALL), ok(FINAL)] if method == "agent" else [ok(FINAL)]
    seen = replies(monkeypatch, *script * 2)
    use_client(monkeypatch, cfg)
    rows = run(method, snaps, "all", 2, tmp_path / "out")
    assert [r["requests"] for r in rows] == [calls, calls] and len(seen) == 2 * calls
    rows = run(method, snaps, "all", 2, tmp_path / "out")  # the same command again: every reply is on disk
    assert [r["requests"] for r in rows] == [0, 0] and len(seen) == 2 * calls


# ---------- choosing a model ----------
def test_provider_and_model_options(cfg):
    assert LLMClient(cfg).providers[0]["model"] == "ma"
    p = LLMClient(cfg, provider="pb").providers[0]
    assert (p["model"], p["base_url"], p["rpd"]) == ("mb", "http://b", 50)
    assert LLMClient(cfg, model="ma2").providers[0]["provider"] == "pa"
    for bad in ({"provider": "pa"}, {"model": "nope"}, {"provider": "pb", "model": "ma"}):
        with pytest.raises(SystemExit):
            LLMClient(cfg, **bad)


def test_no_fallback_with_a_chosen_model_never_switches(cfg, monkeypatch):
    cfg["fallback"] = {"provider": "pa", "model": "ma"}
    seen = replies(monkeypatch, default=Resp(400, {"error": "bad"}))
    c = LLMClient(cfg, provider="pb", no_fallback=True)
    with pytest.raises(LLMError):
        ask(c, 0)
    assert {u for u, _ in seen} == {"http://b/chat/completions"} and "HTTP 400" in c.provider_failed


def test_real_settings_have_limits_and_no_fallback(tmp_path):
    cfg = {**settings()["llm"], "cache_dir": str(tmp_path)}
    limits = {(p, m): (d["rpm"], d["tpm"], d["rpd"]) for p, v in cfg["providers"].items()
              for m, d in v["models"].items()}
    assert limits == {("groq", "openai/gpt-oss-120b"): (10, 8000, 100),
                      ("gemini", "gemma-4-31b-it"): (30, 16000, 14400),
                      ("gemini", "gemini-3.5-flash-lite"): (15, 250000, 500)}
    groq = LLMClient(cfg, no_fallback=False, provider="groq", model="openai/gpt-oss-120b")
    assert len(groq.providers) == 1 and groq.providers[0]["reasoning_effort"] == "medium"
    pacer = groq.pacers["groq:openai/gpt-oss-120b"]
    assert (pacer.max_requests, pacer.max_tokens) == (8, 6400)
    main = LLMClient(cfg, no_fallback=False)  # the main model, see docs/decisions/0004
    assert [(p["provider"], p["model"]) for p in main.providers] == [("gemini", "gemini-3.5-flash-lite")]
    pacer = main.pacers["gemini:gemini-3.5-flash-lite"]
    assert (pacer.max_requests, pacer.max_tokens) == (12, 200000)
