"""worker-service: reads order jobs from a Redis stream and marks orders as processed."""
import os
import time

import psycopg
import redis
from opentelemetry import metrics, trace

from common.telemetry import meter, setup_logging

log = setup_logging()
tracer = trace.get_tracer("worker")
WORK_DELAY_MS = int(os.environ.get("WORK_DELAY_MS", "20"))
STREAM, GROUP, NAME = "orders", "workers", "worker-1"
r = redis.Redis(host=os.environ.get("REDIS_HOST", "toxiproxy"), port=int(os.environ.get("REDIS_PORT", "16379")),
                socket_timeout=5)
DSN = (f"host={os.environ.get('DATABASE_HOST', 'toxiproxy')} port={os.environ.get('DATABASE_PORT', '15432')} "
       f"dbname=rca user=rca password=rca connect_timeout=3")

JOBS = meter.create_counter("rca.worker.jobs", description="jobs processed")
JOB_DURATION = meter.create_histogram("rca.worker.job.duration_ms", description="job duration in ms")


def _queue_length(_options):
    try:
        groups = r.xinfo_groups(STREAM)
        g = next((x for x in groups if x["name"] in (GROUP, GROUP.encode())), None)
        lag = (g.get("lag") or 0) + (g.get("pending") or 0) if g else r.xlen(STREAM)
    except redis.RedisError:
        return
    yield metrics.Observation(lag)


meter.create_observable_gauge("rca.worker.queue_length", callbacks=[_queue_length])


def main():
    while True:
        try:
            r.xgroup_create(STREAM, GROUP, id="0", mkstream=True)
            break
        except redis.ResponseError:
            break  # group exists
        except redis.RedisError as e:
            log.error("queue unavailable: %s", e)
            time.sleep(2)

    conn = None
    last_report, done = time.time(), 0
    while True:
        try:
            if conn is None or conn.closed:
                conn = psycopg.connect(DSN, autocommit=True)
            batches = r.xreadgroup(GROUP, NAME, {STREAM: ">"}, count=10, block=1000) or []
            for _, messages in batches:
                for msg_id, fields in messages:
                    with tracer.start_as_current_span("process order"):
                        t0 = time.perf_counter()
                        time.sleep(WORK_DELAY_MS / 1000)
                        conn.execute("UPDATE orders SET status = 'processed' WHERE id = %s",
                                     (int(fields[b"order_id"]),))
                        r.xack(STREAM, GROUP, msg_id)
                        JOBS.add(1)
                        JOB_DURATION.record((time.perf_counter() - t0) * 1000)
                        done += 1
            if time.time() - last_report >= 15:
                log.info("processed %d jobs in last 15 s", done)
                last_report, done = time.time(), 0
        except (redis.RedisError, psycopg.Error) as e:
            log.error("job processing failed: %s", str(e).strip()[:200])
            conn = None
            time.sleep(1)


if __name__ == "__main__":
    main()
