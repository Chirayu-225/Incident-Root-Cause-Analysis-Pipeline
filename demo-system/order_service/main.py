"""order-service: business logic, Postgres reads and writes, and jobs for the worker."""
import os
import random
import time

import psycopg
import redis
import uvicorn
from fastapi import FastAPI, HTTPException
from opentelemetry import metrics
from psycopg_pool import ConnectionPool, PoolTimeout

from common import ctl
from common.telemetry import add_http_metrics, meter, setup_logging

log = setup_logging()
VERSION = os.environ.get("APP_VERSION", "1.4.0")
DB_HOST = os.environ.get("DATABASE_HOST", "toxiproxy")
DSN = (f"host={DB_HOST} port={os.environ.get('DATABASE_PORT', '15432')} dbname=rca user=rca password=rca "
       f"connect_timeout=3")
POOL_SIZE = int(os.environ.get("DB_POOL_SIZE", "10"))
BUG_RATE = float(os.environ.get("BUG_RATE", "0.5"))  # share of order lists that fail in version 1.5.0
pool = ConnectionPool(DSN, min_size=1, max_size=POOL_SIZE, timeout=5, open=False)
queue = redis.Redis(host=os.environ.get("REDIS_HOST", "toxiproxy"), port=int(os.environ.get("REDIS_PORT", "16379")),
                    socket_timeout=2)

DB_DURATION = meter.create_histogram("rca.db.query.duration_ms", description="query duration in ms")


def _pool_in_use(_options):
    s = pool.get_stats()
    yield metrics.Observation(s.get("pool_size", 0) - s.get("pool_available", 0))


meter.create_observable_gauge("rca.db.pool.in_use", callbacks=[_pool_in_use])

app = FastAPI()
add_http_metrics(app)
ctl.register(app, log)


@app.on_event("startup")
def startup():
    pool.open(wait=False)
    log.info("order-service %s started", VERSION)


def query(sql: str, args=(), fetch: str = "all"):
    t0 = time.perf_counter()
    try:
        with pool.connection() as conn:
            cur = conn.execute(sql, args)
            if fetch == "all":
                return cur.fetchall()
            if fetch == "one":
                return cur.fetchone()
            return None
    except PoolTimeout:
        log.error("could not get a database connection within 5 s (pool size %d)", POOL_SIZE)
        raise HTTPException(503, "database busy") from None
    except psycopg.OperationalError as e:
        log.error("database error: %s", str(e).strip()[:200])
        raise HTTPException(503, "database error") from None
    finally:
        ms = (time.perf_counter() - t0) * 1000
        DB_DURATION.record(ms, {"op": sql.split()[0].lower()})
        if ms > 500:
            log.warning("query on %s took %.0f ms", sql.split("FROM")[-1].split()[0] if "FROM" in sql else "db", ms)


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/products/{pid}")
def product(pid: int):
    row = query("SELECT id, name, price FROM products WHERE id = %s", (pid,), "one")
    if not row:
        raise HTTPException(404, "not found")
    return {"id": row[0], "name": row[1], "price": float(row[2])}


@app.get("/orders")
def orders(customer_id: int):
    rows = query("SELECT id, product_id, status FROM orders WHERE customer_id = %s "
                 "ORDER BY created_at DESC LIMIT 20", (customer_id,))
    if VERSION == "1.5.0" and random.random() < BUG_RATE:  # the bug shipped in 1.5.0
        log.error("KeyError: 'currency' while building order list")
        raise HTTPException(500, "internal error")
    return [{"id": r[0], "product_id": r[1], "status": r[2]} for r in rows]


@app.post("/orders")
def create_order(body: dict):
    row = query("INSERT INTO orders (customer_id, product_id) VALUES (%s, %s) RETURNING id",
                (int(body.get("customer_id", 1)), int(body.get("product_id", 1))), "one")
    try:
        queue.xadd("orders", {"order_id": row[0]})
    except redis.RedisError as e:
        log.error("could not enqueue order %s: %s", row[0], e)
    return {"id": row[0], "status": "new"}


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8001, log_level="warning")
