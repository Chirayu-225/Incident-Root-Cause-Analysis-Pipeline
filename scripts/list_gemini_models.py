"""Print the Gemini API model IDs that the configured key can use (IDs only, never the key).

Usage: python -m scripts.list_gemini_models [substring ...]     (default: gemma flash-lite)
"""
from __future__ import annotations

import os
import sys

import httpx

from rca.config import load_env

URL = "https://generativelanguage.googleapis.com/v1beta/models"


def main() -> int:
    load_env()  # the same call the runner makes
    wanted = sys.argv[1:] or ["gemma", "flash-lite"]
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key:
        print("GEMINI_API_KEY is not set")
        return 1
    ids: list[str] = []
    params = {"pageSize": 1000}
    while True:
        try:
            r = httpx.get(URL, params=params, headers={"x-goog-api-key": key}, timeout=30)
        except httpx.HTTPError as e:
            print(f"network error: {type(e).__name__}")
            return 1
        if r.status_code != 200:
            print(f"HTTP {r.status_code}")
            return 1
        d = r.json()
        ids += [m["name"].removeprefix("models/") for m in d.get("models", [])]
        if not d.get("nextPageToken"):
            break
        params["pageToken"] = d["nextPageToken"]
    for i in sorted(i for i in ids if any(w in i for w in wanted)):
        print(i)
    return 0


if __name__ == "__main__":
    sys.exit(main())
