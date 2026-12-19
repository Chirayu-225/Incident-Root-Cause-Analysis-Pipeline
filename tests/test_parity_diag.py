from scripts.parity_diag import compare_traces


def row(tid, dur, status="ok", start=1000):
    return {"trace_id": tid, "span_name": "op", "duration_ms": dur, "status": status, "start_ts": start}


def test_compare_traces_counts_sides_and_differences():
    snap = [row("a", 100), row("b", 200), row("c", 300, start=1007), row("d", 50, "error")]
    live = [row("b", 200), row("c", 350, start=1007), row("d", 50, "ok"), row("e", 10, start=1038)]
    r = compare_traces(snap, live, window_start=1000)
    assert (r["count_snapshot"], r["count_live"]) == (4, 4)
    assert r["only_snapshot"] == ["a"] and r["only_live"] == ["e"] and r["both"] == 3
    assert r["different"] == 2  # c: duration differs; d: status differs
    assert r["max_duration_diff_ms"] == 50
    assert r["buckets_only_snapshot"]["0-5"] == 1  # (1000 - 1000) % 30 = 0
    assert r["buckets_only_live"]["0-5"] == 0 and r["buckets_only_live"]["0-5"] + r["buckets_only_live"]["5-10"] == 1
    assert compare_traces([], [])["max_duration_diff_ms"] == 0
