"""The 55 scenarios: split rules, variation axes and labels. No Docker needed."""
import json
import re
from collections import defaultdict

import pytest
import yaml

from faults.injector import catalog, plan
from rca.config import ROOT
from rca.leakcheck import leak_terms
from recorder.run_scenarios import expand

CFG = yaml.safe_load((ROOT / "eval" / "scenarios.yaml").read_text(encoding="utf-8"))
SCENARIOS = CFG["scenarios"]
FAULTS = catalog()["faults"]
AXES = ("service", "strength", "traffic")
CALIBRATION = "v6"  # optional, tune only: measures the validity thresholds at the weakest strength


def key(sc):
    return tuple(sc[a] for a in AXES)


def by_fault():
    out = defaultdict(list)
    for sc in SCENARIOS:
        out[sc["fault"]].append(sc)
    return out


def test_ten_faults_five_variations():
    groups = by_fault()
    assert set(groups) == set(FAULTS) and len(SCENARIOS) == 55
    assert len({sc["id"] for sc in SCENARIOS}) == 55
    for fault, scs in groups.items():
        variations = [sc["variation"] for sc in scs]
        assert variations[:5] == ["v1", "v2", "v3", "v4", "v5"], fault
        assert variations[5:] in ([], [CALIBRATION]), fault
        assert all(sc["id"] == f"{fault}_{sc['variation']}" for sc in scs)


def test_split_rule():
    assert sum(sc["split"] == "tune" for sc in SCENARIOS) == 25
    assert sum(sc["split"] == "holdout" for sc in SCENARIOS) == 30
    for fault, scs in by_fault().items():
        tune = {key(sc) for sc in scs if sc["split"] == "tune"}
        holdout = {key(sc) for sc in scs if sc["split"] == "holdout"}
        assert tune and holdout, f"{fault} must be in both splits"
        assert not tune & holdout, f"{fault}: a tune and a holdout scenario share (service, strength, traffic)"
        assert len(tune) + len(holdout) == len(scs), f"{fault}: two variations are identical"


def test_calibration_scenarios_are_tune_only_and_unique():
    for fault, scs in by_fault().items():
        for sc in scs:
            if sc["variation"] == CALIBRATION:
                others = {key(other) for other in scs if other is not sc}
                assert sc["split"] == "tune", sc["id"]
                assert key(sc) not in others, f"{sc['id']} repeats another scenario of {fault}"


def test_variation_axes_are_correct_and_at_least_two():
    exceptions = CFG["axis_exceptions"]
    for fault, scs in by_fault().items():
        base = scs[0]
        assert base["variation_axes"] == []
        for sc in scs[1:]:
            diff = [a for a in AXES if sc[a] != base[a]]
            assert sc["variation_axes"] == diff, sc["id"]
            if sc["variation"] != CALIBRATION and sc["variation"] not in exceptions.get(fault, []):
                assert len(diff) >= 2, f"{sc['id']} differs from v1 in only {diff}"
    for fault, variations in exceptions.items():  # only a fault with no strength setting may use this
        assert not FAULTS[fault].get("strengths"), fault
        assert len(variations) <= 2


def test_traffic_levels():
    levels = CFG["traffic"]
    assert levels["low"] < levels["normal"] < levels["high"]
    assert {sc["traffic"] for sc in SCENARIOS} == set(levels)
    assert {sc["rate"] for sc in expand()} == set(levels.values())


@pytest.mark.parametrize("sc", SCENARIOS, ids=lambda sc: sc["id"])
def test_labels_and_steps(sc):
    spec = FAULTS[sc["fault"]]
    p = plan(sc["fault"], sc["service"], sc["strength"])  # raises on an unknown service or strength
    assert (sc["strength"] is None) == (not spec.get("strengths"))
    params = p["params"]
    assert params["accepted_categories"] == [sc["fault"]]  # one real cause, one accepted category
    assert sc["service"] in params["accepted_components"], f"{sc['id']}: the target is not an accepted component"
    assert not re.search(r"\{\w+\}", json.dumps([p["inject"], p["stop"]])), "unfilled placeholder"
    text = params["alert"].lower() + " " + " ".join(
        s["detail"].lower() for s in p["inject"] if s["type"] == "ledger")
    assert not [t for t in leak_terms() if t in text], "the alert or a deploy note names the cause"


def test_no_decoy_deploy_on_the_same_service():
    for sc in SCENARIOS:
        if sc["fault"] == "bad_config_deploy" and sc["service"] == "api-service":
            assert 0 not in sc["noise"], sc["id"]  # noise 0 is an image deploy on api-service
