import hashlib
import logging
import time
import uuid
from collections.abc import Callable

import httpx

from copilot.approvals import INCIDENT_TTL_S, KEY, audit, register
from copilot.models import Alert, Diagnosis

log = logging.getLogger(__name__)
LIMIT = 2000


def _header(iid: str, alert: Alert) -> str:
    return f"🚨 {alert.alertname} · {alert.namespace}/{alert.pod or '-'} · incident {iid}"


def format_message(incident_id: str, alert: Alert, d: Diagnosis, verified: bool, approval_min: int = 30) -> str:
    quotes = [f"```\n{q[:300]}\n```" for q in d.quotes[:3]]
    head = f"{_header(incident_id, alert)}\nCategory: {d.category} · Verified: {'✅' if verified else '⚠️ unverified'}\n"
    tail = "\nProposed action: none" if d.action == "none" else (
        f"\nProposed action: {d.action} {(d.target or '')[:100]} — approve within {approval_min} min".replace("  ", " "))
    root = f"Root cause: {d.root_cause[:800]}"
    while quotes and len(head + root + "\n" + "\n".join(quotes) + tail) > LIMIT:
        quotes.pop()
    body = head + root + "\n" + "\n".join(quotes) + tail
    if len(body) > LIMIT:
        root = root[: len(root) - (len(body) - LIMIT) - 1] + "…"
        body = head + root + "\n" + "\n".join(quotes) + tail
    return body


def format_failure(incident_id: str, alert: Alert, error: str) -> str:
    return f"{_header(incident_id, alert)}\n❌ Diagnosis failed: {error}"[:LIMIT]


def buttons(iid: str) -> list:
    return [{"type": 1, "components": [
        {"type": 2, "style": 3, "label": "Approve", "custom_id": f"oc:approve:{iid}"},
        {"type": 2, "style": 4, "label": "Reject", "custom_id": f"oc:reject:{iid}"},
    ]}]


def format_outcome(s, recheck_min: int = 10) -> str:
    res = s.get("action_result", "")
    match s["outcome"]:
        case "resolved":
            return f"✅ {res}; alert cleared"
        case "still_firing":
            return f"⚠️ {res}; alert still firing after {recheck_min} min"
        case "action_failed":
            return f"❌ action failed: {res}"
        case "rejected":
            return f"Rejected by {s.get('approver', '')}, no change made"
        case "expired":
            return "Approval expired, no change made"
        case _:
            return "unknown outcome"


def post_message(token: str, channel_id: str, content: str, components: list | None = None,
                 reply_to: str | None = None) -> str:
    body: dict = {"content": content, "allowed_mentions": {"parse": []}}
    if components:
        body["components"] = components
    if reply_to:
        body["message_reference"] = {"message_id": reply_to}
    r = httpx.post(f"https://discord.com/api/v10/channels/{channel_id}/messages",
                   headers={"Authorization": f"Bot {token}"}, json=body, timeout=10)
    r.raise_for_status()
    return r.json()["id"]


def _dump(s, k: str) -> str:
    """Eval bookkeeping is fail-soft: a missing or unserializable field must not fail the incident."""
    try:
        return s[k].model_dump_json()
    except Exception:  # noqa: BLE001
        return ""


def process_entry(fields: dict, graph, r, post: Callable[[str], None], callbacks: list | None = None,
                  approval_timeout_s: int = 1800, entry_id: bytes | str = "") -> str:
    if entry_id:  # stable per stream entry: a replayed entry maps to the same incident and checkpoint thread
        iid = hashlib.sha1(entry_id.encode() if isinstance(entry_id, str) else entry_id).hexdigest()[:12]
    else:
        iid = uuid.uuid4().hex[:12]
    key = f"incident:{iid}"
    config = {"configurable": {"thread_id": iid}, "callbacks": callbacks or [],
              "metadata": {"incident_id": iid, "langfuse_session_id": iid}}
    if r.exists(key):  # replay of an entry already recorded
        status, at = r.hmget(key, "status", "diagnosed_at")
        # crashed between hset and register: re-register so buttons and the sweep work (an in-flight claim must click again)
        if status == b"awaiting_approval" and r.zscore(KEY, iid) is None and "approval" in graph.get_state(config).next:
            log.warning("incident %s was never registered; registering on replay", iid)
            register(r, iid, (float(at) if at else time.time()) + approval_timeout_s)
        else:
            log.info("incident %s already recorded; skipping replay", iid)
        return iid
    raw = fields.get("alert", fields.get(b"alert"))
    try:
        alert = Alert.model_validate_json(raw)
    except Exception as e:  # malformed entry: record it, nothing to post about
        log.exception("bad stream entry")
        try:
            r.hset(key, mapping={"status": "failed", "error": f"bad entry: {e}"[:500]})
            r.expire(key, INCIDENT_TTL_S)
        except Exception:
            log.exception("could not store incident %s", iid)
        return iid
    paused = False
    try:
        snap = graph.get_state(config)
        if "message_id" in snap.values:  # notify already ran (crashed after it): recover from the checkpoint, don't re-post
            log.warning("incident %s recovered from checkpoint", iid)
            s, paused = snap.values, "approval" in snap.next
        else:
            s = graph.invoke({"incident_id": iid, "alert": alert}, config=config)
            paused = "__interrupt__" in s
        diagnosed_at = time.time()
        d = s["diagnosis"]
        fields_out = {
            "status": "awaiting_approval" if paused else "diagnosed", "category": d.category, "action": d.action, "target": d.target or "",
            "verified": int(s["verified"]), "root_cause": d.root_cause,
            "alert_json": alert.model_dump_json(), "diagnosis_json": d.model_dump_json(),
            **{f"{k}_json": _dump(s, k) for k in ("triage", "evidence", "diagnosis_raw")}, "diagnosed_at": diagnosed_at,
        }
    except Exception as e:
        log.exception("incident %s failed", iid)
        err = str(e)[:500]
        fields_out = {"status": "failed", "error": err, "alert_json": alert.model_dump_json()}
        try:
            post(format_failure(iid, alert, err))
        except Exception:
            log.exception("failure post failed for %s", iid)
    try:
        r.hset(key, mapping=fields_out)  # before register: a fast click's resume() must not be overwritten
        r.expire(key, INCIDENT_TTL_S)
    except Exception:
        log.exception("could not store incident %s", iid)
        return iid
    if paused:
        try:
            register(r, iid, time.time() + approval_timeout_s)
        except Exception:  # unregistered: buttons would say "handled" and the sweep would never expire it
            log.exception("could not register approval for %s", iid)
            try:  # the zadd may have landed: a later click or sweep must not act on a "no action" incident
                r.zrem(KEY, iid)
            except Exception:
                log.exception("could not unregister %s", iid)
            err = "approval could not be registered; no action will be taken"
            try:
                r.hset(key, mapping={"status": "failed", "error": err})
            except Exception:
                log.exception("could not mark incident %s failed", iid)
            try:
                post(format_failure(iid, alert, err))
            except Exception:
                log.exception("failure post failed for %s", iid)
            return iid
        try:
            audit(r, iid, "proposed", detail=f"{d.action} {d.target or ''}".strip())
        except Exception:
            log.exception("could not audit incident %s", iid)
    return iid
