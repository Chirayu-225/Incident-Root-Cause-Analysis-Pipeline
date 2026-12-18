import pytest

from rca.backends.base import ToolError
from rca.backends.snapshot import SnapshotBackend


def test_metrics_aligned_to_grid(samples):
    b = SnapshotBackend(samples["sample_01"])
    a = b.alert()
    res = b.query_metrics("postgres", "p95_latency_ms", a["window_start"] + 7, a["ts"] - 3)
    assert res["start"] % 15 == 0 and res["end"] % 15 == 0
    assert all(ts % 15 == 0 for ts, _ in res["points"])
    assert res["summary"]["max"] > 500


def test_no_data_after_cutoff(samples):
    b = SnapshotBackend(samples["sample_01"])
    a = b.alert()
    res = b.query_metrics("api-service", "p95_latency_ms", a["ts"] - 60, a["ts"] + 3600)
    assert res["end"] <= a["ts"]
    logs = b.search_logs("any", "INFO", "", a["ts"] - 60, a["ts"] + 3600)
    assert all(line["ts"] <= a["ts"] for line in logs["lines"])


def test_bad_input_is_a_tool_error(samples):
    b = SnapshotBackend(samples["sample_01"])
    with pytest.raises(ToolError):
        b.query_metrics("nope", "p95_latency_ms", 0, 10)
    with pytest.raises(ToolError):
        b.query_metrics("postgres", "rate(http[5m])", 0, 10)
    with pytest.raises(ToolError):
        b.search_logs("any", "LOUD", "", 0, 10)


def test_logs_traces_and_deploys(samples):
    b = SnapshotBackend(samples["sample_03"])
    a = b.alert()
    logs = b.search_logs("order-service", "ERROR", "connect", a["window_start"], a["ts"])
    assert logs["count"] > 0 and logs["lines"][0]["trace_id"]
    trace = b.get_trace(logs["lines"][0]["trace_id"])
    assert {sp["service"] for sp in trace["spans"]} >= {"api-service", "order-service"}
    found = b.find_traces("order-service", 1000, "error", a["window_start"], a["ts"])
    assert found["count"] > 0
    deploys = b.list_deploy_events(a["window_start"], a["ts"])
    assert any(d["kind"] == "config" for d in deploys["events"])
    assert ["api-service", "order-service"] in b.get_service_map()["edges"]


def test_backend_has_no_access_to_truth(samples):
    b = SnapshotBackend(samples["sample_01"])
    assert not any("truth" in name for name in dir(b))
