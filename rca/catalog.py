"""Fault catalog and scenario list: loading and parameter filling. Pure code: no Docker, no network, no LLM."""
from __future__ import annotations

import re

import yaml

from rca.config import ROOT


def catalog() -> dict:
    return yaml.safe_load((ROOT / "faults" / "catalog.yaml").read_text(encoding="utf-8"))


def scenarios() -> dict:
    return yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8"))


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
