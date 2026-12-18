"""api-service: public endpoints. Uses a Redis cache and calls order-service."""
import json
import os

import httpx
import redis
import uvicorn
from fastapi import FastAPI, HTTPException

from common import ctl
from common.telemetry import add_http_metrics, meter, setup_logging

log = setup_logging()
ORDER_URL = os.environ.get("ORDER_URL", "http://toxiproxy:18001")
CACHE_TTL_S = int(os.environ.get("CACHE_TTL_S", "300"))
cache = redis.Redis(host=os.environ.get("REDIS_HOST", "toxiproxy"), port=int(os.environ.get("REDIS_PORT", "16379")),
                    socket_timeout=1, socket_connect_timeout=1)
client = httpx.Client(base_url=ORDER_URL, timeout=3.0)
CACHE_REQ = meter.create_counter("rca.cache.requests", description="cache lookups by result")

app = FastAPI()
add_http_metrics(app)
ctl.register(app, log)


def _upstream(method: str, path: str, **kw):
    try:
        r = client.request(method, path, **kw)
    except httpx.TimeoutException:
        log.error("upstream order-service timed out after 3 s on %s", path)
        raise HTTPException(504, "upstream timeout") from None
    except httpx.HTTPError as e:
        log.error("upstream order-service unreachable: %s", e)
        raise HTTPException(502, "upstream error") from None
    if r.status_code >= 500:
        log.error("upstream order-service returned %s on %s", r.status_code, path)
        raise HTTPException(502, "upstream error")
    return r.json()


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/products/{pid}")
def product(pid: int):
    key = f"product:{pid}"
    try:
        hit = cache.get(key)
    except redis.RedisError as e:
        log.error("cache unavailable: %s", e)
        hit = None
        CACHE_REQ.add(1, {"result": "error"})
    else:
        CACHE_REQ.add(1, {"result": "hit" if hit else "miss"})
    if hit:
        return json.loads(hit)
    data = _upstream("GET", f"/products/{pid}")
    try:
        cache.setex(key, CACHE_TTL_S, json.dumps(data))
    except redis.RedisError as e:
        log.error("cache write failed: %s", e)
    return data


@app.get("/orders")
def orders(customer_id: int):
    return _upstream("GET", "/orders", params={"customer_id": customer_id})


@app.post("/orders")
def create_order(body: dict):
    return _upstream("POST", "/orders", json=body)


if __name__ == "__main__":
    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="warning")
