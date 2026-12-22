"""Demo service: one image, three roles (SERVICE=frontend|orders|inventory).

frontend -> orders -> inventory -> Postgres. Test bed for the copilot only.
"""
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request

import psycopg
import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from prometheus_client import CollectorRegistry, Counter, Histogram, generate_latest

SERVICE = os.environ.get("SERVICE", "frontend")
DATABASE_URL = os.environ.get("DATABASE_URL")
DOWNSTREAM = os.environ.get("DOWNSTREAM")  # e.g. http://orders:8000

FAIL_ROUTE = os.environ.get("FAIL_ROUTE") == "1"

logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
log = logging.getLogger("demo")

registry = CollectorRegistry()
REQUESTS = Counter("http_requests", "HTTP requests", ["status"], registry=registry)
LATENCY = Histogram("http_request_duration_seconds", "Request latency", registry=registry)

FLAGS = {"cpu": False, "slow": False, "leak": False, "disk": False}
LEAKED_MEM: list = []
LEAKED_CONNS: list = []

app = FastAPI()


@app.middleware("http")
async def metrics(request: Request, call_next):
    if request.url.path in ("/metrics", "/healthz"):
        return await call_next(request)
    start = time.perf_counter()
    try:
        response = await call_next(request)
        status = response.status_code
    except Exception:
        status = 500
        raise
    finally:
        REQUESTS.labels(status=str(status)).inc()
        LATENCY.observe(time.perf_counter() - start)
    return response


@app.get("/metrics")
def metrics_endpoint() -> Response:
    return Response(generate_latest(registry), media_type="text/plain")


def _burn() -> None:
    end = time.perf_counter() + 0.15
    while time.perf_counter() < end:
        pass


def _leak_worker() -> None:
    while FLAGS["leak"]:
        LEAKED_MEM.append(bytearray(b"x" * 1024 * 1024))  # touched, so it counts toward the limit
        time.sleep(0.1)


def _disk_worker() -> None:
    chunk = b"x" * 1024 * 1024
    with open("/tmp/fill", "wb") as f:
        for _ in range(100):
            if not FLAGS["disk"]:
                break
            f.write(chunk)
            f.flush()


def _conn_leak() -> None:
    while True:
        try:
            LEAKED_CONNS.append(psycopg.connect(DATABASE_URL, connect_timeout=5))
        except psycopg.Error as e:
            log.error("ERROR db connect failed: %s", e)
            return


@app.post("/fault/{name}")
def fault(name: str) -> dict:
    if name == "reset":
        for k in FLAGS:
            FLAGS[k] = False
        LEAKED_MEM.clear()
        while LEAKED_CONNS:
            LEAKED_CONNS.pop().close()
        if os.path.exists("/tmp/fill"):
            os.remove("/tmp/fill")
        return {"fault": "reset", "on": False}
    if name in ("cpu", "slow"):
        FLAGS[name] = True
    elif name in ("leak", "disk"):
        FLAGS[name] = True
        threading.Thread(target=_leak_worker if name == "leak" else _disk_worker, daemon=True).start()
    elif name == "conn-leak":
        _conn_leak()
    else:
        return JSONResponse({"error": "unknown fault"}, status_code=404)
    return {"fault": name, "on": True}


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/")
def index():
    if FAIL_ROUTE:
        log.error("ERROR FAIL_ROUTE enabled, returning 500")
        return JSONResponse({"error": "FAIL_ROUTE"}, status_code=500)
    if FLAGS["cpu"]:
        _burn()
    if DOWNSTREAM:
        url = f"{DOWNSTREAM}/"
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                return {"service": SERVICE, "downstream": r.read().decode()}
        except OSError as e:  # URLError, HTTPError, TimeoutError, ConnectionResetError
            log.error("ERROR upstream %s failed: %s", url, e)
            return JSONResponse({"error": "upstream failed"}, status_code=502)
    try:
        with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
            if FLAGS["slow"]:
                log.warning("WARN slow query: select pg_sleep(1.5)")
                conn.execute("select pg_sleep(1.5)")
            return {"service": SERVICE, "db_time": str(conn.execute("select now()").fetchone()[0])}
    except psycopg.Error as e:
        log.error("ERROR %s: %s", "too many clients" if "too many clients" in str(e) else "db query failed", e)
        return JSONResponse({"error": "db"}, status_code=500)


if __name__ == "__main__":
    if os.environ.get("CRASH_ON_START") == "1" or not DATABASE_URL:
        print("Error: DATABASE_URL is not set", file=sys.stderr, flush=True)
        sys.exit(1)
    uvicorn.run(app, host="0.0.0.0", port=8000)
