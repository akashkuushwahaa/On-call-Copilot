import asyncio
import hmac
import logging

import redis
from fastapi import APIRouter, HTTPException, Request

from copilot.evidence import redact
from copilot.models import Alert

router = APIRouter()
log = logging.getLogger(__name__)


def parse_alertmanager(payload: dict, watch_namespaces: tuple[str, ...]) -> list[Alert]:
    out = []
    for a in payload.get("alerts", []):
        if not isinstance(a, dict) or not a.get("fingerprint") or not isinstance(a.get("labels", {}), dict):
            log.warning("skipping malformed alert entry: %s", redact(repr(a)))
            continue
        labels = {k: redact(v) for k, v in a.get("labels", {}).items()}
        ns = labels.get("namespace", "")
        if a.get("status") != "firing" or (watch_namespaces and ns not in watch_namespaces):
            continue
        out.append(Alert(
            fingerprint=a["fingerprint"], alertname=labels.get("alertname", ""), namespace=ns,
            pod=labels.get("pod"), labels=labels, annotations={k: redact(v) for k, v in a.get("annotations", {}).items()},
            starts_at=a.get("startsAt", ""),
        ))
    return out


def enqueue(r: redis.Redis, alert: Alert, ttl_s: int) -> bool:
    if not r.set(f"dedupe:{alert.fingerprint}", 1, nx=True, ex=ttl_s):
        return False
    try:
        r.xadd("alerts", {"alert": alert.model_dump_json()}, maxlen=10000, approximate=True)
    except Exception:
        r.delete(f"dedupe:{alert.fingerprint}")  # let Alertmanager's retry through
        raise
    return True


@router.post("/alerts")
async def post_alerts(request: Request) -> dict:
    s, r = request.app.state.settings, request.app.state.redis
    auth, want = request.headers.get("authorization", ""), f"Bearer {s.webhook_token}"
    # bytes: compare_digest raises on non-ASCII str
    if not s.webhook_token or not hmac.compare_digest(auth.encode(), want.encode()):
        log.warning("rejected /alerts: missing or wrong bearer token")
        raise HTTPException(401, "missing or invalid bearer token")
    try:
        payload = await request.json()
    except ValueError:
        raise HTTPException(400, "invalid JSON body") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("alerts"), list):
        raise HTTPException(400, "body must be an object with an 'alerts' list")
    alerts = parse_alertmanager(payload, s.watch_namespaces)
    # off the event loop: a slow Redis must not stall /healthz
    queued = await asyncio.to_thread(lambda: sum(enqueue(r, a, s.dedupe_ttl_s) for a in alerts))
    return {"queued": queued}


@router.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}
