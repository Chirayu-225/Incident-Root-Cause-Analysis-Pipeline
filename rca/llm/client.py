"""LLM client for the OpenAI-compatible APIs of Groq and Gemini. One model per run; a fallback is optional.

- The model comes from settings.yaml, or from `provider` / `model` (runner options --provider and --model).
- Requests are paced under each model's rpm and tpm, and counted per Pacific day (rca/llm/limits.py).
- `request_cap` limits the HTTP requests of one scenario and `total_cap` those of the whole client (BudgetStop).
- The model name in each API reply is recorded next to the configured one (`answered_model`).

- Every response is cached on disk (key = provider + full request + run number), so repeat runs are independent
  and an interrupted run can resume. Run 0 keeps the key without a number: replies cached earlier stay valid.
- Retries with backoff: up to 6 attempts on a 5xx (waits of 5, 10, 20, 40 and 60 s), 4 on a 429 or a network
  error, then fails (or switches provider, if a fallback is set). A wait longer
  than max_wait_s (a daily quota, for example) fails at once.
- Every call is logged with its provider and model. A fallback is shown as an error.
- An optional scenario deadline stops all calls and waits (ScenarioTimeout). Time spent waiting after a 5xx or a
  429 does not count toward it. A scenario that waited more than max_provider_wait_s (600) in total for provider
  errors ends with a provider failure (ProviderWaitLimit), never with a timeout.
- Output is validated with Pydantic; one repair retry on invalid JSON.
- Every HTTP attempt is recorded in `LLMClient.trace` (messages sent, raw reply, tokens, status, waits) so a run
  can be inspected afterwards (rca/eval/trace.py). Recording changes no behaviour.
- `no_fallback=True` (or the env var RCA_NO_FALLBACK=1) uses the primary provider only; the fallback is never tried.
  When only one provider is left (no fallback set, or no_fallback), a provider failure (HTTP 5xx, timeouts, 429 after
  retries) ends the call with an LLMError and sets `provider_failed`. Two invalid replies in a row are the model's
  failure: they do not set `provider_failed`, so the run is still scored.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, ValidationError

from rca.config import ROOT, settings
from rca.llm.limits import DailyUsage, Pacer


class LLMError(RuntimeError):
    pass


class ProviderWaitLimit(LLMError):
    """The scenario waited too long in total for provider errors. A provider failure, not a model failure."""


class InvalidOutput(LLMError):
    """The model answered, but not in the required format. This is the model's failure, not the provider's."""


class ScenarioTimeout(RuntimeError):
    """The scenario ran out of time. Not an LLMError: it must not trigger the fallback provider."""


RETRY_5XX_WAITS = (5, 10, 20, 40, 60)  # seconds between the 6 attempts at one request that gets an HTTP 5xx
OTHER_ATTEMPTS = 4                      # attempts at one request that gets a 429 or a network error


class BudgetStop(RuntimeError):
    """A request cap was reached. Not an LLMError: it says nothing about the model's answer."""


def log(msg: str) -> None:
    print(f"[llm] {msg}", file=sys.stderr, flush=True)


@dataclass
class Usage:
    calls: int = 0
    cached_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    models: set = field(default_factory=set)
    fallback_calls: int = 0
    log: list = field(default_factory=list)  # one entry per call: provider, model, tokens, fallback error

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def add(self, meta: dict) -> None:
        self.log.append({k: meta.get(k) for k in ("provider", "model", "answered_model", "cached",
                                                  "prompt_tokens", "completion_tokens", "latency_s", "fallback_from")})
        self.fallback_calls += int(bool(meta.get("fallback_from")))
        self.calls += 1
        self.cached_calls += int(bool(meta.get("cached")))
        self.prompt_tokens += int(meta.get("prompt_tokens") or 0)
        self.completion_tokens += int(meta.get("completion_tokens") or 0)
        if meta.get("model"):
            self.models.add(f"{meta.get('provider')}:{meta['model']}")

    def as_dict(self) -> dict:
        return {"calls": self.calls, "cached_calls": self.cached_calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "models": sorted(self.models),
                "fallback_calls": self.fallback_calls, "log": self.log}


def extract_json(text: str) -> str:
    """Return the first JSON object in the reply. Anything after it is ignored."""
    start = text.find("{")
    if start == -1:
        raise ValueError("no JSON object in reply")
    _, end = json.JSONDecoder().raw_decode(text, start)
    return text[start:end]


def model_name(name: str | None) -> str | None:
    """The model name as configured: Gemini may answer with a "models/" prefix."""
    return name.removeprefix("models/") if name else None


def retry_after_s(r) -> float | None:
    """The wait the API asks for: the retry-after header, or Gemini's retryDelay in the error body."""
    header = (r.headers.get("retry-after") or "").strip().removesuffix("s")
    body = re.search(r'"retryDelay":\s*"([0-9.]+)s"', r.text or "")
    for value in (header, body.group(1) if body else ""):
        try:
            return float(value)
        except ValueError:
            continue
    return None


def resolve_provider(cfg: dict, choice: dict) -> dict:
    """Add the URL, key name, limits and options from cfg["providers"] to a {provider, model} choice."""
    known = (cfg.get("providers") or {}).get(choice["provider"], {})
    base = {k: v for k, v in known.items() if k != "models"}
    return {**base, **(known.get("models") or {}).get(choice.get("model"), {}), **choice}


def choose_model(cfg: dict, provider: str | None, model: str | None) -> dict:
    """The entry for --provider / --model. Only models listed in settings.yaml, because they have known limits."""
    found = [{"provider": p, "model": m} for p, d in (cfg.get("providers") or {}).items() for m in d["models"]
             if provider in (None, p) and model in (None, m)]
    if len(found) != 1:
        options = [f"{p}:{m}" for p, d in (cfg.get("providers") or {}).items() for m in d["models"]]
        why = "matches no model" if not found else "matches more than one model"
        raise SystemExit(f"--provider {provider} --model {model} {why} in settings.yaml; available: {options}")
    return found[0]


class LLMClient:
    def __init__(self, cfg: dict | None = None, offline: bool = False, no_fallback: bool | None = None,
                 provider: str | None = None, model: str | None = None, request_cap: int | None = None,
                 total_cap: int | None = None):
        cfg = cfg or settings()["llm"]
        if no_fallback is None:
            no_fallback = os.environ.get("RCA_NO_FALLBACK", "").strip().lower() in ("1", "true", "yes")
        self.no_fallback = no_fallback
        primary = choose_model(cfg, provider, model) if provider or model else cfg.get("primary")
        self.providers = [resolve_provider(cfg, p)
                          for p in (primary, None if no_fallback else cfg.get("fallback")) if p]
        margin = cfg.get("limit_margin", 0.2)
        self.pacers = {self._key(p): Pacer(p["rpm"], p["tpm"], margin) for p in self.providers if p.get("rpm")}
        self.daily_reserve = cfg.get("daily_reserve", 15)
        self.request_cap, self.total_cap = request_cap, total_cap
        self.scenario_requests = self.total_requests = 0  # HTTP requests, every retry included
        self.temperature = cfg.get("temperature", 0)
        self.max_tokens = cfg.get("max_tokens", 1500)
        self.timeout = cfg.get("timeout_s", 60)
        self.min_interval = cfg.get("min_interval_s", 0)
        self.cache_dir = ROOT / cfg.get("cache_dir", ".cache/llm")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        usage_file = cfg.get("usage_file")
        self.daily = DailyUsage(ROOT / usage_file if usage_file else self.cache_dir.parent / "usage.json")
        self.max_wait = cfg.get("max_wait_s", 60)  # longest single wait before switching provider
        self.offline = offline  # True = cache only, never call the network
        self.max_provider_wait = cfg.get("max_provider_wait_s", 600)  # total per scenario
        self.provider_waited = 0.0
        self.deadline: float | None = None
        self.run = 0  # part of the cache key, set by start_scenario
        self._last_call = 0.0
        self.trace: list[dict] = []           # one entry per HTTP attempt (or disk-cache hit)
        self.provider_failed: str | None = None   # set when the only provider failed (no fallback)

    # ---------- scenario time limit ----------
    def start_scenario(self, seconds: float | None, run: int = 0) -> None:
        self.run = run
        self.deadline = time.time() + seconds if seconds else None
        self.trace = []
        self.provider_failed = None
        self.scenario_requests = 0
        self.provider_waited = 0.0

    def end_scenario(self) -> None:
        self.deadline = None

    def _remaining(self) -> float | None:
        if self.deadline is None:
            return None
        left = self.deadline - time.time()
        if left <= 0:
            raise ScenarioTimeout("scenario time limit reached")
        return left

    def _sleep(self, seconds: float) -> None:
        left = self._remaining()
        if left is not None and seconds >= left:
            raise ScenarioTimeout("scenario time limit reached while waiting for the provider")
        time.sleep(seconds)

    def _wait_for_provider(self, seconds: float) -> None:
        """Wait after a 5xx or a 429. The wait is not scenario time: the deadline moves by the same amount."""
        time.sleep(seconds)
        self.provider_waited += seconds
        if self.deadline is not None:
            self.deadline += seconds
        if self.provider_waited > self.max_provider_wait:
            raise ProviderWaitLimit(f"waited {self.provider_waited:.0f} s in total for provider errors "
                                    f"(over {self.max_provider_wait:.0f} s)")

    # ---------- request limits ----------
    @staticmethod
    def _key(p: dict) -> str:
        return f"{p['provider']}:{p['model']}"

    def daily_left(self) -> int | None:
        """Requests left today for the configured model, or None if it has no daily limit."""
        p = self.providers[0]
        return max(0, p["rpd"] - self.daily.count(self._key(p))) if p.get("rpd") else None

    def total_cap_reached(self) -> bool:
        return self.total_cap is not None and self.total_requests >= self.total_cap

    def _check_caps(self) -> None:
        if self.request_cap is not None and self.scenario_requests >= self.request_cap:
            raise BudgetStop(f"request cap reached ({self.request_cap} per run)")
        if self.total_cap_reached():
            raise BudgetStop(f"request cap reached ({self.total_cap} in total)")

    def _wait_for_slot(self, p: dict, msgs: list[dict], entry: dict) -> None:
        """Wait until the request fits the pacing limits, then count it as sent."""
        pacer = self.pacers.get(self._key(p))
        wait = self.min_interval - (time.time() - self._last_call)
        if pacer:
            entry["estimated_tokens"] = pacer.estimate(msgs)
            if entry["estimated_tokens"] > pacer.max_tokens:
                log(f"{self._key(p)}: one request of about {entry['estimated_tokens']} tokens is over the "
                    f"per-minute margin of {pacer.max_tokens:.0f}; sending it alone")
            wait = max(wait, pacer.wait_needed(entry["estimated_tokens"]))
        if wait > 0:
            entry["interval_wait_s"] = round(wait, 3)
            self._sleep(wait)
        self._last_call = time.time()
        self.scenario_requests += 1
        self.total_requests += 1
        self.daily.add(self._key(p))

    # ---------- calls ----------
    def complete(self, messages: list[dict], model_cls: type[BaseModel]) -> tuple[BaseModel, dict]:
        self._remaining()
        errors, invalid = [], False
        for i, p in enumerate(self.providers):
            key = os.environ.get(p["api_key_env"], "")
            if not key and not self.offline:
                errors.append(f"{p['provider']}: {p['api_key_env']} not set")
                self._warn_fallback(p, errors[-1], i)
                continue
            try:
                obj, meta = self._complete_with(p, key, messages, model_cls)
            except LLMError as e:
                invalid = invalid or isinstance(e, InvalidOutput)
                errors.append(f"{p['provider']}: {e}")
                self._warn_fallback(p, str(e), i)
                continue
            if errors:
                meta["fallback_from"] = "; ".join(errors)
            tokens = f"{meta.get('prompt_tokens', 0)}+{meta.get('completion_tokens', 0)}"
            log(f"call ok: {meta['provider']}:{meta['model']} cached={meta['cached']} tokens={tokens}")
            return obj, meta
        why = "; ".join(errors) or "no provider configured"
        if len(self.providers) == 1 and not invalid:  # no fallback left to try
            self.provider_failed = why
        raise LLMError(why)

    def _warn_fallback(self, p: dict, why: str, i: int) -> None:
        nxt = self.providers[i + 1] if i + 1 < len(self.providers) else None
        target = f"falling back to {nxt['provider']}:{nxt['model']}" if nxt else "no fallback left"
        log(f"ERROR {p['provider']}:{p['model']} failed ({why[:200]}); {target}")

    def _complete_with(self, p, key, messages, model_cls):
        msgs = list(messages)
        meta_total: dict = {}
        for _ in range(2):
            text, meta = self._chat(p, key, msgs)
            for k in ("prompt_tokens", "completion_tokens"):
                meta_total[k] = meta_total.get(k, 0) + (meta.get(k) or 0)
            meta_total.update({k: meta.get(k) for k in ("provider", "model", "answered_model", "cached")})
            meta_total["latency_s"] = round(meta_total.get("latency_s", 0) + (meta.get("latency_s") or 0), 3)
            try:
                obj = model_cls.model_validate_json(extract_json(text)), meta_total
                if self.trace:
                    self.trace[-1]["parsed"] = obj[0].model_dump(exclude_none=True)
                return obj
            except (ValidationError, ValueError) as e:
                if self.trace:
                    self.trace[-1]["parse_error"] = str(e)[:600]
                msgs = msgs + [
                    {"role": "assistant", "content": text},
                    {"role": "user", "content": f"That reply is invalid: {str(e)[:600]}\n"
                                                f"Reply again with one valid JSON object."},
                ]
        raise InvalidOutput("invalid output twice")

    @staticmethod
    def _entry(p: dict, msgs: list[dict], **kw) -> dict:
        return {"provider": p["provider"], "model": p["model"], "answered_model": None, "messages": list(msgs),
                "cached": False, "finish_reason": None, "estimated_tokens": None, "status": None,
                "prompt_tokens": None, "completion_tokens": None, "cached_tokens": None,
                "waited_s": 0, "interval_wait_s": 0, "latency_s": None, "raw_reply": None, "reasoning": None,
                "parsed": None, "parse_error": None, "error": None, **kw}

    def _chat(self, p: dict, key: str, msgs: list[dict]) -> tuple[str, dict]:
        payload = {"model": p["model"], "messages": msgs, "temperature": self.temperature,
                   "max_tokens": self.max_tokens}
        if p.get("json_mode", True):
            payload["response_format"] = {"type": "json_object"}
        if p.get("reasoning_effort"):
            payload["reasoning_effort"] = p["reasoning_effort"]
        key_parts = [p["provider"], payload] + ([{"run": self.run}] if self.run else [])
        digest = hashlib.sha256(json.dumps(key_parts, sort_keys=True).encode()).hexdigest()
        cache_file = self.cache_dir / f"{digest}.json"
        if cache_file.exists():
            d = json.loads(cache_file.read_text(encoding="utf-8"))
            self.trace.append(self._entry(p, msgs, cached=True, raw_reply=d["text"], status=None,
                                          answered_model=d["meta"].get("answered_model"),
                                          prompt_tokens=d["meta"].get("prompt_tokens"),
                                          completion_tokens=d["meta"].get("completion_tokens")))
            return d["text"], {**d["meta"], "cached": True}
        if self.offline:
            raise LLMError("cache miss in offline mode")

        last = "no attempt"
        for attempt in range(len(RETRY_5XX_WAITS) + 1):
            self._check_caps()
            entry = self._entry(p, msgs)
            self._wait_for_slot(p, msgs, entry)
            pacer = self.pacers.get(self._key(p))
            slot = pacer.sent(entry["estimated_tokens"]) if pacer else None
            left = self._remaining()
            t0 = time.time()
            try:
                r = httpx.post(f"{p['base_url']}/chat/completions", json=payload,
                               timeout=min(self.timeout, left) if left else self.timeout,
                               headers={"Authorization": f"Bearer {key}"})
            except httpx.HTTPError as e:
                last = f"network error: {e}"
                entry.update(error=last[:300], waited_s=2 ** attempt)
                self.trace.append(entry)
                if attempt >= OTHER_ATTEMPTS - 1:
                    break
                self._sleep(2 ** attempt)
                continue
            entry.update(status=r.status_code, latency_s=round(time.time() - t0, 3))
            self.trace.append(entry)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                entry["error"] = r.text[:500]
                asked = retry_after_s(r)
                if r.status_code >= 500:  # a busy server: wait longer between more attempts
                    if attempt >= len(RETRY_5XX_WAITS):
                        break
                    default = RETRY_5XX_WAITS[attempt]
                else:
                    if attempt >= OTHER_ATTEMPTS - 1:
                        break
                    default = 2 ** (attempt + 1)
                delay = asked if asked is not None else default
                if delay > self.max_wait:  # e.g. a daily quota: fail instead of hanging
                    raise LLMError(f"{last}, retry-after {delay:.0f} s is over the {self.max_wait:.0f} s cap")
                log(f"{p['provider']} {last}, retrying in {delay:.0f} s")
                entry["waited_s"] = delay
                self._wait_for_provider(delay)
                continue
            if r.status_code == 400 and "output_parse_failed" in r.text:  # Groq could not parse the model output
                last = "HTTP 400 output_parse_failed"
                entry["error"] = r.text[:500]
                continue
            if r.status_code >= 400:
                entry["error"] = r.text[:500]
                raise LLMError(f"HTTP {r.status_code}: {r.text[:300]}")
            d = r.json()
            message = d["choices"][0]["message"]
            text = message.get("content") or ""
            if not text.strip():  # gpt-oss sometimes writes the action into "reasoning" and leaves content empty
                reasoning = message.get("reasoning") or ""
                start = reasoning.find('{"action"')
                text = reasoning[start:] if start >= 0 else ""
            usage = d.get("usage") or {}
            if pacer:
                pacer.correct(slot, msgs, usage.get("prompt_tokens"))
            answered = model_name(d.get("model"))
            entry.update(answered_model=answered, finish_reason=d["choices"][0].get("finish_reason"),
                         raw_reply=text, reasoning=(message.get("reasoning") or "")[:4000] or None,
                         prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                         cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
            meta = {"provider": p["provider"], "model": p["model"], "answered_model": answered, "cached": False,
                    "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                    "latency_s": round(time.time() - t0, 3)}
            if text:  # never cache an empty reply
                cache_file.write_text(json.dumps({"text": text, "meta": meta}), encoding="utf-8")
            return text, meta
        raise LLMError(f"gave up after retries ({last})")


class FakeLLM:
    """Scripted replies, for tests. Same interface as LLMClient."""

    def __init__(self, replies: list[str], tokens: int = 0):
        self.replies = list(replies)
        self.tokens = tokens  # fake prompt tokens per call, for budget tests
        self.seen: list[list[dict]] = []

    def complete(self, messages, model_cls):
        self.seen.append(list(messages))
        if not self.replies:
            raise LLMError("FakeLLM has no more replies")
        obj = model_cls.model_validate_json(extract_json(self.replies.pop(0)))
        return obj, {"provider": "fake", "model": "fake", "cached": False,
                     "prompt_tokens": self.tokens, "completion_tokens": 0}
