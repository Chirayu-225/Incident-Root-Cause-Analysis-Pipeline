"""Record scenarios: reset, load, noise, fault, alert, export. Needs Docker.

Usage:
  python -m recorder.run_scenarios --only slow_db_query_v1     # one scenario
  python -m recorder.run_scenarios --priority                  # the 30 priority scenarios
  python -m recorder.run_scenarios                             # all 50 (run overnight)

Keep the laptop plugged in and turn off sleep during long runs.
"""
from __future__ import annotations

import argparse
import time
from pathlib import Path

import yaml

from faults.injector import RUNTIME, catalog, compose, inject, noise, stop
from rca.config import ROOT, settings
from recorder.exporter import export


def expand(priority_only: bool = False) -> list[dict]:
    cfg = yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8"))
    faults = cfg["priority"] if priority_only else cfg["faults"]
    out = []
    for f in faults:
        for vid, var in cfg["variations"].items():
            out.append({"id": f"{f}_{vid}", "fault": f, "variation": vid, **cfg["defaults"], **var})
    return out


def reset() -> None:
    print("  reset stack")
    compose("down", "-v", check=False)
    for f in RUNTIME.glob("*.env"):
        f.unlink()
    (ROOT / settings()["live"]["deploy_ledger"]).unlink(missing_ok=True)
    compose("up", "-d", "--build", "--wait")


def record(sc: dict, out_dir: Path) -> Path:
    fault = catalog()["faults"][sc["fault"]]
    print(f"== {sc['id']}")
    reset()
    compose("--profile", "load", "run", "-d", "--rm", "-e", f"RATE={sc['rate']}", "-e", "DURATION=60m", "k6")
    window_start = int(time.time())
    time.sleep(sc["warmup_s"] // 2)
    for i in sc.get("noise", []):
        noise(i)
    time.sleep(sc["warmup_s"] - sc["warmup_s"] // 2)

    print("  start condition")
    inject(sc["fault"])
    time.sleep(sc["fault_s"])
    alert_ts = int(time.time())
    time.sleep(sc["flush_s"])  # let the last scrape and log batch land

    path = out_dir / f"{sc['id']}.db"
    export(path, scenario_id=sc["id"], split=sc["split"], alert_ts=alert_ts, alert_text=fault["alert"],
           window_start=window_start,
           truth={"fault_type": sc["fault"], "component": fault["accepted_components"][0],
                  "variation": sc["variation"], "accepted_categories": fault["accepted_categories"],
                  "accepted_components": fault["accepted_components"]})
    stop(sc["fault"])
    compose("--profile", "load", "stop", "k6", check=False)
    print(f"  wrote {path}")
    return path


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--only", help="record one scenario id, e.g. slow_db_query_v1")
    ap.add_argument("--priority", action="store_true", help="only the 6 priority faults")
    ap.add_argument("--out", default=str(ROOT / "snapshots" / "recorded"))
    ap.add_argument("--skip-existing", action="store_true")
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    scenarios = [s for s in expand(a.priority) if not a.only or s["id"] == a.only]
    if not scenarios:
        raise SystemExit("no matching scenario")
    for sc in scenarios:
        if a.skip_existing and (out / f"{sc['id']}.db").exists():
            continue
        try:
            record(sc, out)
        except Exception as e:  # keep going overnight; check the log in the morning
            print(f"  FAILED {sc['id']}: {e}")


if __name__ == "__main__":
    main()
