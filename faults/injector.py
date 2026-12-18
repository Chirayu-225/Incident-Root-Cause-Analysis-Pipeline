"""Start and stop faults and noise from faults/catalog.yaml. Needs the Docker stack.

Usage:
  python -m faults.injector inject slow_db_query
  python -m faults.injector stop slow_db_query
  python -m faults.injector noise 0
"""
from __future__ import annotations

import json
import subprocess
import sys
import time

import httpx
import yaml

from rca.config import ROOT, settings

TOXI = "http://localhost:8474"
CTL_PORTS = {"api-service": 8000, "order-service": 8001}
RUNTIME = ROOT / "runtime"
COMPOSE = ["docker", "compose", "--profile", "app", "--profile", "telemetry"]


def catalog() -> dict:
    return yaml.safe_load((ROOT / "faults" / "catalog.yaml").read_text(encoding="utf-8"))


def compose(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([*COMPOSE, *args], cwd=ROOT, check=check, capture_output=True, text=True)


def write_ledger(service: str, kind: str, detail: str) -> None:
    """Neutral deploy record. Never name the fault here."""
    path = ROOT / settings()["live"]["deploy_ledger"]
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": int(time.time()), "service": service, "kind": kind, "detail": detail}) + "\n")


def run_step(step: dict) -> None:
    t = step["type"]
    if t == "sql":
        compose("exec", "-T", "postgres", "psql", "-U", "rca", "-d", "rca", "-c", step["sql"])
    elif t == "env":
        RUNTIME.mkdir(exist_ok=True)
        lines = [f"{k}={v}" for k, v in step["vars"].items()]
        (RUNTIME / f"{step['service']}.env").write_text("\n".join(lines) + "\n", encoding="utf-8")
        compose("up", "-d", "--no-deps", "--force-recreate", step["service"])
    elif t == "env_clear":
        (RUNTIME / f"{step['service']}.env").unlink(missing_ok=True)
        compose("up", "-d", "--no-deps", "--force-recreate", step["service"])
    elif t == "ctl":
        httpx.post(f"http://localhost:{CTL_PORTS[step['service']]}/internal/ctl", json=step["body"],
                   timeout=5).raise_for_status()
    elif t == "toxic":
        httpx.post(f"{TOXI}/proxies/{step['proxy']}/toxics", json=step["body"], timeout=5).raise_for_status()
    elif t == "toxic_clear":
        for tox in httpx.get(f"{TOXI}/proxies/{step['proxy']}/toxics", timeout=5).json():
            httpx.delete(f"{TOXI}/proxies/{step['proxy']}/toxics/{tox['name']}", timeout=5)
    elif t == "proxy":
        httpx.post(f"{TOXI}/proxies/{step['proxy']}", json={"enabled": step["enabled"]}, timeout=5).raise_for_status()
    elif t == "stop":
        compose("stop", step["service"])
    elif t == "start":
        compose("start", step["service"])
    elif t == "redis":
        compose("exec", "-T", "redis", "redis-cli", *step["cmd"])
    elif t == "ledger":
        write_ledger(step["service"], step["kind"], step["detail"])
    else:
        raise ValueError(f"unknown step type {t}")


def inject(fault: str) -> None:
    for step in catalog()["faults"][fault]["inject"]:
        run_step(step)


def stop(fault: str) -> None:
    for step in catalog()["faults"][fault]["stop"]:
        run_step(step)


def noise(index: int) -> None:
    run_step(catalog()["noise"][index])


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("inject", "stop", "noise"):
        raise SystemExit(__doc__)
    cmd, arg = sys.argv[1], sys.argv[2]
    {"inject": inject, "stop": stop, "noise": lambda a: noise(int(a))}[cmd](arg)
    print(f"{cmd} {arg}: done")
