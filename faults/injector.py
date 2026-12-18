"""Start and stop faults and noise from faults/catalog.yaml. Needs the Docker stack.

Usage:
  python -m faults.injector inject slow_db_query [service] [strength]
  python -m faults.injector stop slow_db_query [service] [strength]
  python -m faults.injector noise 0

The service and strength default to the first service and to 1.0 (see faults/catalog.yaml).
"""
from __future__ import annotations

import json
import re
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


def resolve(fault: str, service: str | None = None, strength: float | None = None) -> dict:
    """Parameters and labels for one fault at one service and strength. Raises KeyError on an unknown choice."""
    spec = catalog()["faults"][fault]
    services = spec.get("services") or {}
    service = service or next(iter(services), None)
    if service is not None and service not in services:
        raise KeyError(f"{fault}: unknown service {service!r}; use one of {list(services)}")
    strengths = spec.get("strengths") or {}
    if strengths:
        strength = 1.0 if strength is None else float(strength)
        if strength not in strengths:
            raise KeyError(f"{fault}: unknown strength {strength}; use one of {list(strengths)}")
    elif strength is not None:
        raise KeyError(f"{fault} has no strength setting")
    own = services.get(service) or {}
    return {"service": service, "strength": strength, **own, **(strengths.get(strength) or {}),
            "alert": own.get("alert", spec["alert"]),
            "accepted_categories": spec["accepted_categories"],
            "accepted_components": own.get("accepted_components", spec["accepted_components"])}


def fill(obj, params: dict):
    """Replace {name} placeholders. A value that is only a placeholder keeps its type."""
    if isinstance(obj, str):
        whole = re.fullmatch(r"\{(\w+)\}", obj)
        if whole and whole.group(1) in params:
            return params[whole.group(1)]
        return re.sub(r"\{(\w+)\}", lambda m: str(params.get(m.group(1), m.group(0))), obj)
    if isinstance(obj, dict):
        return {fill(k, params): fill(v, params) for k, v in obj.items()}
    if isinstance(obj, list):
        return [fill(v, params) for v in obj]
    return obj


def plan(fault: str, service: str | None = None, strength: float | None = None) -> dict:
    """The inject and stop steps with every placeholder filled, plus the labels. No Docker needed."""
    params = resolve(fault, service, strength)
    spec = catalog()["faults"][fault]
    return {"params": params, "inject": fill(spec["inject"], params), "stop": fill(spec["stop"], params)}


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


def inject(fault: str, service: str | None = None, strength: float | None = None) -> None:
    for step in plan(fault, service, strength)["inject"]:
        run_step(step)


def stop(fault: str, service: str | None = None, strength: float | None = None) -> None:
    for step in plan(fault, service, strength)["stop"]:
        run_step(step)


def noise(index: int) -> None:
    run_step(catalog()["noise"][index])


if __name__ == "__main__":
    if not 3 <= len(sys.argv) <= 5 or sys.argv[1] not in ("inject", "stop", "noise"):
        raise SystemExit(__doc__)
    cmd, arg, extra = sys.argv[1], sys.argv[2], sys.argv[3:]
    if cmd == "noise":
        noise(int(arg))
    else:
        service = extra[0] if extra else None
        strength = float(extra[1]) if len(extra) > 1 else None
        {"inject": inject, "stop": stop}[cmd](arg, service, strength)
    print(f"{cmd} {arg}: done")
