import sqlite3

import pytest

from scripts.make_sample_snapshots import SCENARIOS, make


@pytest.fixture(scope="session")
def samples(tmp_path_factory):
    out = tmp_path_factory.mktemp("snapshots")
    return {name: make(out, name, kind, inj, alert, truth, seed=100 + i)
            for i, (name, kind, inj, alert, truth) in enumerate(SCENARIOS)}


@pytest.fixture
def make_snapshot(tmp_path):
    """Build a small fake snapshot with the real writer. Returns the file path.

    kind: "queue" (a queue backlog), "logs" (KeyError log lines only), "spans" (slow api-service spans only).
    """
    from rca.snapshot.writer import SnapshotWriter

    alerts = {"queue": "customers report orders stay in status 'new'",
              "logs": "error rate of api-service above 5%", "spans": "p95 latency of api-service above 1 s"}
    faults = {"queue": ("queue_backlog", "worker-service"), "logs": ("bad_code_deploy", "order-service"),
              "spans": ("network_latency", "order-service")}

    def build(name="fake", *, kind="queue", symptom=True, alert=True, alert_text=None, alert_after=180,
              fault_start_ts=True, scenario_id=None):
        t0 = 1_765_000_000 // 15 * 15
        fault_at = t0 + 600
        alert_ts = fault_at + alert_after
        path = tmp_path / f"{name}.db"
        fault, component = faults[kind]
        metrics, logs, spans = [], [], []
        for t in range(t0, alert_ts + 1, 15):
            if kind == "queue":
                q = 3.0 + (max(0, t - fault_at) / 15 * 12 if symptom else 0)
                metrics.append((t, "worker-service", "queue_length", q))
            if kind == "logs" and symptom and fault_at <= t:
                line = (t, "order-service", "ERROR", "KeyError: 'currency' while building order list", None, None)
                logs += [line, line]
            if kind == "spans":
                slow = symptom and t >= fault_at
                spans.append(("t" * 31 + str(t % 10), f"s{t}", None, "api-service", "GET /orders", float(t),
                              1200.0 if slow else 80.0, "ok"))
        meta = dict(scenario_id=scenario_id or name, alert_ts=alert_ts if alert else 0,
                    alert_text=(alert_text or alerts[kind]) if alert else "", window_start=t0,
                    data_cutoff_ts=alert_ts, split="tune", synthetic=True)
        if fault_start_ts:
            meta.update(fault_start_ts=fault_at, fault_s=180)
        with SnapshotWriter(path) as w:
            w.set_meta(**meta)
            w.add_metrics(metrics)
            w.add_logs(logs)
            w.add_spans(spans)
            w.set_truth(fault, component, "test", [fault], [component])
        return path
    return build


@pytest.fixture
def set_fault():
    """Rewrite the fault in a fake snapshot's truth row. Returns the path."""
    def change(path, fault):
        conn = sqlite3.connect(path)
        conn.execute("UPDATE truth SET fault_type = ?", (fault,))
        conn.commit()
        conn.close()
        return path
    return change
