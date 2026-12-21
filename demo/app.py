"""Demo service: one image, three roles (SERVICE=frontend|orders|inventory).

frontend -> orders -> inventory -> Postgres. Test bed for the copilot only.
"""
import os
import sys
import urllib.request

import psycopg
import uvicorn
from fastapi import FastAPI

SERVICE = os.environ.get("SERVICE", "frontend")
DATABASE_URL = os.environ.get("DATABASE_URL")
DOWNSTREAM = os.environ.get("DOWNSTREAM")  # e.g. http://orders:8000

app = FastAPI()


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/")
def index() -> dict:
    if DOWNSTREAM:
        with urllib.request.urlopen(f"{DOWNSTREAM}/", timeout=5) as r:
            return {"service": SERVICE, "downstream": r.read().decode()}
    with psycopg.connect(DATABASE_URL, connect_timeout=5) as conn:
        return {"service": SERVICE, "db_time": str(conn.execute("select now()").fetchone()[0])}


if __name__ == "__main__":
    if os.environ.get("CRASH_ON_START") == "1" or not DATABASE_URL:
        print("Error: DATABASE_URL is not set", file=sys.stderr, flush=True)
        sys.exit(1)
    uvicorn.run(app, host="0.0.0.0", port=8000)
