import redis
from fastapi import APIRouter, Request

from copilot.models import Alert

router = APIRouter()


def parse_alertmanager(payload: dict, watch_namespaces: tuple[str, ...]) -> list[Alert]:
    out = []
    for a in payload.get("alerts", []):
        labels = a.get("labels", {})
        ns = labels.get("namespace", "")
        if a.get("status") != "firing" or (watch_namespaces and ns not in watch_namespaces):
            continue
        out.append(Alert(
            fingerprint=a["fingerprint"], alertname=labels.get("alertname", ""), namespace=ns,
            pod=labels.get("pod"), labels=labels, annotations=a.get("annotations", {}),
            starts_at=a.get("startsAt", ""),
        ))
    return out


def enqueue(r: redis.Redis, alert: Alert, ttl_s: int) -> bool:
    if not r.set(f"dedupe:{alert.fingerprint}", 1, nx=True, ex=ttl_s):
        return False
    r.xadd("alerts", {"alert": alert.model_dump_json()})
    return True


@router.post("/alerts")
async def post_alerts(request: Request) -> dict:
    s, r = request.app.state.settings, request.app.state.redis
    alerts = parse_alertmanager(await request.json(), s.watch_namespaces)
    return {"queued": sum(enqueue(r, a, s.dedupe_ttl_s) for a in alerts)}


@router.get("/healthz")
async def healthz() -> dict:
    return {"ok": True}
