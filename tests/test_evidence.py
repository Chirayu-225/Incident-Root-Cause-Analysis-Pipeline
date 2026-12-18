from rca.eval.evidence import check, evidence_validity

CALLS = {
    "call_1": {"call_id": "call_1",
               "result": {"summary": {"max": 950.0, "first": 12.0}, "events": [{"kind": "config"}]}},
    "call_2": {"call_id": "call_2", "result": {"summary": {"max": 100.0}}},
    "call_3": {"call_id": "call_3", "result": {"error": "unknown service"}},
}


def p(**kw):
    return {"call_id": "call_1", "field": "summary.max", "op": "gt", "value": 500, **kw}


def test_numeric_ops():
    assert check(p(), CALLS)[0]
    assert not check(p(op="lt"), CALLS)[0]
    assert check(p(op="eq", value=950), CALLS)[0]


def test_contains_and_paths():
    assert check(p(field="events.0.kind", op="contains", value="config"), CALLS)[0]
    assert not check(p(field="events.5.kind", op="contains", value="config"), CALLS)[0]


def test_ratio():
    assert check(p(op="ratio_gt", value=5, ref_call_id="call_2", ref_field="summary.max"), CALLS)[0]
    assert not check(p(op="ratio_gt", value=50, ref_call_id="call_2", ref_field="summary.max"), CALLS)[0]


def test_invalid_citations():
    assert check(p(call_id="call_9"), CALLS) == (False, "unknown call_id")
    assert check(p(call_id="call_3"), CALLS) == (False, "cites a failed call")
    assert not check(p(field="summary.nope"), CALLS)[0]


def test_validity_fraction():
    report = {"evidence": [p(), p(call_id="call_9")]}
    assert evidence_validity(report, list(CALLS.values())) == 0.5


def test_eq_text_is_an_exact_match():
    ev = {"field": "events.0.kind", "op": "eq"}
    assert check(p(**ev, value="config"), CALLS)[0]            # correct value passes
    assert check(p(**ev, value="  Config "), CALLS)[0]         # spaces trimmed, case ignored
    assert not check(p(**ev, value="image"), CALLS)[0]         # wrong value fails
    assert not check(p(**ev, value="conf"), CALLS)[0]          # partial match fails
    assert not check(p(**ev, value="config change"), CALLS)[0]  # longer text fails
