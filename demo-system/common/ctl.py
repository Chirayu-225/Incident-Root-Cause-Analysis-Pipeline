"""Runtime switches for test conditions, set through POST /internal/ctl.

The path is excluded from tracing and metrics, and switches never log their names,
so nothing here leaks into the telemetry the agent reads.
"""
import random
import threading
import time

STATE = {"retain": False, "spin": False, "chatter": False}
_retained: list[bytearray] = []


def _background(log):
    last_chatter = 0.0
    while True:
        if STATE["retain"]:
            _retained.append(bytearray(4_000_000))  # memory grows ~4 MB/s until the container limit
        if STATE["spin"]:
            end = time.time() + 0.9
            while time.time() < end:
                pass
        if STATE["chatter"] and time.time() - last_chatter > 20:
            log.warning("slow GC pause %d ms", random.randint(90, 160))
            last_chatter = time.time()
        if not STATE["retain"] and _retained:
            _retained.clear()
        time.sleep(0.1 if STATE["spin"] else 1.0)


def register(app, log) -> None:
    @app.post("/internal/ctl")
    async def ctl(body: dict):
        STATE.update({k: bool(v) for k, v in body.items() if k in STATE})
        return STATE

    threading.Thread(target=_background, args=(log,), daemon=True).start()
