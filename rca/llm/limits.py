"""Free-tier limits: per-minute pacing and a per-day request count.

Both read the clock through `time.time()` and never sleep: the client does the waiting, so a scenario deadline
also covers the pacing waits.
"""
from __future__ import annotations

import json
import math
import os
import time
from collections import deque
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")  # the free-tier day resets at midnight Pacific
WINDOW_S = 60.0


class Pacer:
    """Keeps one model under its requests and input tokens per minute (sliding 60 s window)."""

    def __init__(self, rpm: float, tpm: float, margin: float = 0.2):
        self.max_requests = max(1, math.floor(rpm * (1 - margin)))
        self.max_tokens = tpm * (1 - margin)
        self.tokens_per_char = 0.4  # cautious start (JSON numbers are token-dense); corrected by every reply
        self._sent: deque[list] = deque()  # [sent at, input tokens]

    def estimate(self, messages: list[dict]) -> int:
        return math.ceil(sum(len(m.get("content") or "") for m in messages) * self.tokens_per_char)

    def wait_needed(self, tokens: int) -> float:
        """Seconds until a request of this size fits. A request over the token margin on its own can never fit,
        so it waits for an empty window."""
        now = time.time()
        while self._sent and now - self._sent[0][0] >= WINDOW_S:
            self._sent.popleft()
        requests, used, wait = len(self._sent), sum(s[1] for s in self._sent), 0.0
        for at, n in self._sent:  # oldest first: each one that leaves the window frees its share
            if requests < self.max_requests and used + tokens <= self.max_tokens:
                break
            requests, used, wait = requests - 1, used - n, at + WINDOW_S - now
        return max(wait, 0.0)

    def sent(self, tokens: int) -> list:
        """Record a request at the moment it is sent. Returns the entry, to be corrected later."""
        entry = [time.time(), tokens]
        self._sent.append(entry)
        return entry

    def correct(self, entry: list, messages: list[dict], actual: int | None) -> None:
        """Replace the estimate with the real input tokens from the reply, and learn the ratio."""
        if not actual:
            return
        entry[1] = actual
        chars = sum(len(m.get("content") or "") for m in messages)
        if chars:
            self.tokens_per_char = actual / chars


class DailyUsage:
    """Requests per model per Pacific day, kept in a small JSON file: {"2026-01-31": {"groq:model": 12}}."""

    def __init__(self, path: Path):
        self.path = path

    @staticmethod
    def today() -> str:
        return datetime.fromtimestamp(time.time(), PACIFIC).date().isoformat()

    def _load(self) -> dict:
        return json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {}

    def count(self, model_key: str) -> int:
        return self._load().get(self.today(), {}).get(model_key, 0)

    def add(self, model_key: str) -> None:
        data = self._load()
        day = data.setdefault(self.today(), {})
        day[model_key] = day.get(model_key, 0) + 1
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)  # never leaves a half-written count
