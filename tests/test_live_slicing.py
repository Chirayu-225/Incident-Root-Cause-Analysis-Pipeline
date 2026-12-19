"""LiveBackend slices its Tempo and Loki queries and never cuts a result silently. Fake HTTP, no Docker."""
import httpx
import pytest

from rca.backends.live import LOG_LIMIT, SLICE_MAX, LiveBackend

T = 1_000_000_000  # window start used in the tests


class Resp:
    def __init__(self, data):
        self.data, self.text = data, str(data)[:200]

    def raise_for_status(self):
        pass

    def json(self):
        return self.data


class Fake:
    """Answers /api/search and /api/traces/<id> from a list of (trace_id, span_id, start_s, duration_ms),
    and Loki from `loki`. Every span belongs to api-service. Search leaves out the span IDs in `not_in_search`."""

    def __init__(self, spans=(), loki=None, not_in_search=()):
        self.spans, self.loki, self.not_in_search, self.calls = list(spans), loki, set(not_in_search), []

    def get(self, url, params=None):
        self.calls.append((url, dict(params or {})))
        if "/api/search" in url:
            lo, hi = params["start"], params["end"]
            by_trace = {}
            for tid, sid, start, dur in self.spans:
                if lo <= start <= hi and sid not in self.not_in_search:
                    by_trace.setdefault(tid, []).append({
                        "spanID": sid, "name": "op", "startTimeUnixNano": str(int(start * 1e9)),
                        "durationNanos": str(int(dur * 1e6)), "attributes": []})
            return Resp({"traces": [{"traceID": t, "spanSets": [{"spans": sp}]} for t, sp in by_trace.items()]})
        if "/api/traces/" in url:
            spans = [{"spanId": sid, "name": "op", "startTimeUnixNano": str(int(start * 1e9)),
                      "endTimeUnixNano": str(int(start * 1e9) + int(dur * 1e6))}
                     for tid, sid, start, dur in self.spans if tid == url.rsplit("/", 1)[1]]
            service = [{"key": "service.name", "value": {"stringValue": "api-service"}}]
            return Resp({"batches": [{"resource": {"attributes": service}, "scopeSpans": [{"spans": spans}]}]})
        return Resp(self.loki(params))


def backend(fake):
    b = LiveBackend(T + 120, T, "alert")
    b.http = fake
    return b


def tid(n):
    return f"{n:032x}"


def test_search_is_sliced_with_one_second_overlap():
    fake = Fake()
    backend(fake)._search({"start": T, "end": T + 100})
    got = [(p["start"] - T, p["end"] - T) for _, p in fake.calls]
    assert got == [(0, 30), (30, 60), (60, 90), (90, 100)]


def test_search_of_a_short_window_is_one_slice():
    fake = Fake()
    backend(fake)._search({"start": T, "end": T + 10})
    assert [(p["start"] - T, p["end"] - T) for _, p in fake.calls] == [(0, 10)]


def test_traces_from_several_slices_are_merged_without_duplicate_spans():
    a = tid(1)
    # span "s2" starts at second 30, in both slices [0,30] and [30,60]; "s1" only in the first, "s3" only in the second
    fake = Fake([(a, "s1", T + 10, 5), (a, "s2", T + 30, 5), (a, "s3", T + 45, 9), (tid(2), "x", T + 59, 1)])
    out = backend(fake)._search({"start": T, "end": T + 60})
    assert sorted(t["traceID"] for t in out) == [tid(1), tid(2)]
    spans = next(t for t in out if t["traceID"] == a)["spanSets"][0]["spans"]
    assert sorted(sp["spanID"] for sp in spans) == ["s1", "s2", "s3"]


def test_find_traces_keeps_the_slowest_matching_span_across_slices():
    a = tid(10)
    fake = Fake([(a, "fast", T + 5, 20), (a, "slow", T + 50, 900)])
    out = backend(fake)._find_traces("api-service", 0, "any", T, T + 60)
    assert len(out) == 1 and out[0]["duration_ms"] == 900 and out[0]["trace_id"] == a


def test_find_traces_finds_the_slowest_span_that_search_left_out():
    a = tid(10)
    fake = Fake([(a, "fast", T + 5, 20), (a, "slow", T + 6, 900)], not_in_search=["slow"])
    b = backend(fake)
    found = b._search({"start": T, "end": T + 60})
    assert [sp["spanID"] for sp in found[0]["spanSets"][0]["spans"]] == ["fast"]  # the search lacks "slow"
    out = b._find_traces("api-service", 0, "any", T, T + 60)
    assert [(t["trace_id"], t["duration_ms"], t["start_ts"]) for t in out] == [(a, 900, T + 6)]


def test_find_traces_fetches_a_window_once():
    fake = Fake([(tid(n), "s", T + 5, n) for n in (10, 20, 30)])
    b = backend(fake)
    assert len(b._find_traces("api-service", 0, "any", T, T + 60)) == 3
    calls = len(fake.calls)
    assert len(b._find_traces("api-service", 15, "ok", T, T + 60)) == 2
    assert b._find_traces("order-service", 0, "any", T, T + 60) == []
    assert len(fake.calls) == calls


def test_find_traces_raises_when_a_trace_fetch_fails():
    class Broken(Fake):
        def get(self, url, params=None):
            if url.endswith("/api/traces/" + tid(20)):
                return httpx.Response(500, text="boom", request=httpx.Request("GET", url))
            return super().get(url, params)
    with pytest.raises(httpx.HTTPStatusError, match="boom"):
        backend(Broken([(tid(n), "s", T + 5, n) for n in (10, 20)]))._find_traces("api-service", 0, "any", T, T + 60)


def test_universe_and_error_search_use_slices():
    fake = Fake([(tid(10), "s", T + 5, 1)])
    b = backend(fake)
    assert b.universe_trace_ids(T, T + 70) == [tid(10)]
    starts = [p["start"] - T for _, p in fake.calls]
    assert starts.count(0) == 2 and starts.count(60) == 2  # error search + universe search, 3 slices each
    assert len(fake.calls) == 6


def test_a_slice_with_20000_traces_raises():
    class Many(Fake):
        def get(self, url, params=None):
            return Resp({"traces": [{"traceID": tid(i)} for i in range(SLICE_MAX)]})
    with pytest.raises(RuntimeError, match="20000"):
        backend(Many())._search({"start": T, "end": T + 10})
    class Almost(Fake):
        def get(self, url, params=None):
            return Resp({"traces": [{"traceID": tid(i)} for i in range(SLICE_MAX - 1)]})
    assert len(backend(Almost())._search({"start": T, "end": T + 10})) == SLICE_MAX - 1


def loki_rows(n, base):
    return {"data": {"result": [{"stream": {"service_name": "api-service", "severity_text": "ERROR"},
                                 "values": [[str((base + i % 50) * 10**9), f"m{i}"] for i in range(n)]}]}}


def test_logs_are_read_in_60_second_chunks_and_merged(monkeypatch):
    monkeypatch.setattr("rca.backends.live.LOG_CHUNK_S", 60)  # the chunk size is a setting; this test uses 60
    def loki(p):
        return loki_rows(3, p["start"] // 10**9)
    fake = Fake(loki=loki)
    rows = backend(fake)._logs("any", ["ERROR"], "", T, T + 130)
    spans = [((p["start"] // 10**9) - T, ((p["end"] + 1) // 10**9) - T) for _, p in fake.calls]
    assert spans == [(0, 60), (60, 120), (120, 131)]
    assert len(rows) == 9 and {r["service"] for r in rows} == {"api-service"}


def test_a_log_chunk_with_5000_rows_raises(monkeypatch):
    monkeypatch.setattr("rca.backends.live.LOG_CHUNK_S", 60)
    fake = Fake(loki=lambda p: loki_rows(LOG_LIMIT, p["start"] // 10**9))
    with pytest.raises(RuntimeError, match="5000"):
        backend(fake)._logs("any", ["ERROR"], "", T, T + 130)
    ok = Fake(loki=lambda p: loki_rows(LOG_LIMIT - 1, p["start"] // 10**9))
    assert len(backend(ok)._logs("any", ["ERROR"], "", T, T + 10)) == LOG_LIMIT - 1


def test_a_60_second_window_makes_6_loki_calls_without_overlap_or_gaps():
    fake = Fake(loki=lambda p: loki_rows(1, p["start"] // 10**9))
    backend(fake)._logs("any", ["ERROR"], "", T, T + 59)  # 60 seconds: T .. T+59
    ranges = [(p["start"], p["end"]) for _, p in fake.calls]
    assert len(ranges) == 6
    assert ranges[0][0] == T * 10**9 and ranges[-1][1] == (T + 60) * 10**9 - 1
    for (_, prev_end), (start, _) in zip(ranges, ranges[1:], strict=False):
        assert start == prev_end + 1  # the next chunk starts right after the previous one ends
    assert all(end - start + 1 == 10 * 10**9 for start, end in ranges)


def test_export_stops_and_leaves_no_file_when_a_trace_fetch_fails(tmp_path, monkeypatch):
    from recorder import exporter

    class Stack(Fake):  # Prometheus and Loki answer with nothing; Tempo fails for one trace
        def get(self, url, params=None):
            if url.endswith("/api/traces/" + tid(20)):
                return httpx.Response(500, text="boom", request=httpx.Request("GET", url))
            if "/api/v1/query_range" in url or "/loki/" in url:
                return Resp({"data": {"result": []}})
            return super().get(url, params)

    def live(alert_ts, window_start, alert_text, **kw):
        b = LiveBackend(alert_ts, window_start, alert_text, **kw)
        b.http = Stack([(tid(n), "s", T + 5, n) for n in (10, 20, 30)])
        return b
    monkeypatch.setattr(exporter, "LiveBackend", live)
    path = tmp_path / "snap.db"
    truth = {"fault_type": "queue_backlog", "component": "worker-service", "variation": "v",
             "accepted_categories": ["queue_backlog"], "accepted_components": ["worker-service"]}
    with pytest.raises(httpx.HTTPStatusError, match="boom"):
        exporter.export(path, scenario_id="x", split="tune", alert_ts=T + 60, alert_text="a", window_start=T,
                        truth=truth)
    assert not path.exists()
