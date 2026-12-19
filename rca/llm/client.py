"""LLM client: Groq first, Gemini as fallback, both via the OpenAI-compatible API.

- Every response is cached on disk (key = provider + full request).
- Retries with backoff on 429 and 5xx, then switches provider. A wait longer than max_wait_s
  (a daily quota, for example) switches provider at once.
- Every call is logged with its provider and model. A fallback is shown as an error.
- An optional scenario deadline stops all calls and waits (ScenarioTimeout).
- Output is validated with Pydantic; one repair retry on invalid JSON.
- Every HTTP attempt is recorded in `LLMClient.trace` (messages sent, raw reply, tokens, status, waits) so a run
  can be inspected afterwards (rca/eval/trace.py). Recording changes no behaviour.
- `no_fallback=True` (or the env var RCA_NO_FALLBACK=1) uses the primary provider only: a failure ends the call
  with an LLMError and sets `provider_failed`; the fallback is never tried.
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from dataclasses import dataclass, field

import httpx
from pydantic import BaseModel, ValidationError

from rca.config import ROOT, settings


class LLMError(RuntimeError):
    pass


class ScenarioTimeout(RuntimeError):
    """The scenario ran out of time. Not an LLMError: it must not trigger the fallback provider."""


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
        self.log.append({k: meta.get(k) for k in ("provider", "model", "cached", "prompt_tokens",
                                                  "completion_tokens", "latency_s", "fallback_from")})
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


class LLMClient:
    def __init__(self, cfg: dict | None = None, offline: bool = False, no_fallback: bool | None = None):
        cfg = cfg or settings()["llm"]
        if no_fallback is None:
            no_fallback = os.environ.get("RCA_NO_FALLBACK", "").strip().lower() in ("1", "true", "yes")
        self.no_fallback = no_fallback
        self.providers = [p for p in (cfg.get("primary"), None if no_fallback else cfg.get("fallback")) if p]
        self.temperature = cfg.get("temperature", 0)
        self.max_tokens = cfg.get("max_tokens", 1500)
        self.timeout = cfg.get("timeout_s", 60)
        self.min_interval = cfg.get("min_interval_s", 0)
        self.cache_dir = ROOT / cfg.get("cache_dir", ".cache/llm")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_wait = cfg.get("max_wait_s", 60)  # longest single wait before switching provider
        self.offline = offline  # True = cache only, never call the network
        self.deadline: float | None = None
        self._last_call = 0.0
        self.trace: list[dict] = []           # one entry per HTTP attempt (or disk-cache hit)
        self.provider_failed: str | None = None   # set when no_fallback is on and the primary provider failed

    # ---------- scenario time limit ----------
    def start_scenario(self, seconds: float | None) -> None:
        self.deadline = time.time() + seconds if seconds else None
        self.trace = []
        self.provider_failed = None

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

    # ---------- calls ----------
    def complete(self, messages: list[dict], model_cls: type[BaseModel]) -> tuple[BaseModel, dict]:
        self._remaining()
        errors = []
        for i, p in enumerate(self.providers):
            key = os.environ.get(p["api_key_env"], "")
            if not key and not self.offline:
                errors.append(f"{p['provider']}: {p['api_key_env']} not set")
                self._warn_fallback(p, errors[-1], i)
                continue
            try:
                obj, meta = self._complete_with(p, key, messages, model_cls)
            except LLMError as e:
                errors.append(f"{p['provider']}: {e}")
                self._warn_fallback(p, str(e), i)
                continue
            if errors:
                meta["fallback_from"] = "; ".join(errors)
            tokens = f"{meta.get('prompt_tokens', 0)}+{meta.get('completion_tokens', 0)}"
            log(f"call ok: {meta['provider']}:{meta['model']} cached={meta['cached']} tokens={tokens}")
            return obj, meta
        why = "; ".join(errors) or "no provider configured"
        if self.no_fallback:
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
            meta_total.update({k: meta[k] for k in ("provider", "model", "cached")})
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
        raise LLMError("invalid output twice")

    @staticmethod
    def _entry(p: dict, msgs: list[dict], **kw) -> dict:
        return {"provider": p["provider"], "model": p["model"], "messages": list(msgs), "cached": False,
                "status": None, "prompt_tokens": None, "completion_tokens": None, "cached_tokens": None,
                "waited_s": 0, "interval_wait_s": 0, "latency_s": None, "raw_reply": None, "reasoning": None,
                "parsed": None, "parse_error": None, "error": None, **kw}

    def _chat(self, p: dict, key: str, msgs: list[dict]) -> tuple[str, dict]:
        payload = {"model": p["model"], "messages": msgs, "temperature": self.temperature,
                   "max_tokens": self.max_tokens}
        if p.get("json_mode", True):
            payload["response_format"] = {"type": "json_object"}
        if p.get("reasoning_effort"):
            payload["reasoning_effort"] = p["reasoning_effort"]
        digest = hashlib.sha256(json.dumps([p["provider"], payload], sort_keys=True).encode()).hexdigest()
        cache_file = self.cache_dir / f"{digest}.json"
        if cache_file.exists():
            d = json.loads(cache_file.read_text(encoding="utf-8"))
            self.trace.append(self._entry(p, msgs, cached=True, raw_reply=d["text"], status=None,
                                          prompt_tokens=d["meta"].get("prompt_tokens"),
                                          completion_tokens=d["meta"].get("completion_tokens")))
            return d["text"], {**d["meta"], "cached": True}
        if self.offline:
            raise LLMError("cache miss in offline mode")

        last = "no attempt"
        for attempt in range(4):
            wait = self.min_interval - (time.time() - self._last_call)
            entry = self._entry(p, msgs, interval_wait_s=round(max(wait, 0), 3))
            if wait > 0:
                self._sleep(wait)
            left = self._remaining()
            self._last_call = time.time()
            t0 = time.time()
            try:
                r = httpx.post(f"{p['base_url']}/chat/completions", json=payload,
                               timeout=min(self.timeout, left) if left else self.timeout,
                               headers={"Authorization": f"Bearer {key}"})
            except httpx.HTTPError as e:
                last = f"network error: {e}"
                entry.update(error=last[:300], waited_s=2 ** attempt)
                self.trace.append(entry)
                self._sleep(2 ** attempt)
                continue
            entry.update(status=r.status_code, latency_s=round(time.time() - t0, 3))
            self.trace.append(entry)
            if r.status_code == 429 or r.status_code >= 500:
                last = f"HTTP {r.status_code}"
                retry_after = r.headers.get("retry-after")
                delay = (float(retry_after) if retry_after and retry_after.replace(".", "").isdigit()
                         else 2 ** (attempt + 1))
                if delay > self.max_wait:  # e.g. a daily quota: switch provider instead of hanging
                    raise LLMError(f"{last}, retry-after {delay:.0f} s is over the {self.max_wait:.0f} s cap")
                log(f"{p['provider']} {last}, retrying in {delay:.0f} s")
                entry["waited_s"] = delay
                self._sleep(delay)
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
            entry.update(raw_reply=text, reasoning=(message.get("reasoning") or "")[:4000] or None,
                         prompt_tokens=usage.get("prompt_tokens"), completion_tokens=usage.get("completion_tokens"),
                         cached_tokens=(usage.get("prompt_tokens_details") or {}).get("cached_tokens"))
            meta = {"provider": p["provider"], "model": p["model"], "cached": False,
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
