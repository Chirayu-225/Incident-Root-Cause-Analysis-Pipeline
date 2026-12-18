from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent

CATEGORIES = (
    "slow_db_query",
    "db_pool_exhausted",
    "memory_leak",
    "queue_backlog",
    "network_latency",
    "dependency_failure",
    "bad_config_deploy",
    "bad_code_deploy",
    "cache_stampede",
    "cpu_saturation",
    "unknown",
)


@lru_cache
def settings() -> dict:
    path = Path(os.environ.get("RCA_SETTINGS", ROOT / "config" / "settings.yaml"))
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_env() -> None:
    """Load API keys from .env if python-dotenv is installed."""
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(ROOT / ".env")
