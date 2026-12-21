import logging
import uuid
from collections.abc import Callable

import httpx

from copilot.models import Alert, Diagnosis

log = logging.getLogger(__name__)
LIMIT = 2000


def _header(iid: str, alert: Alert) -> str:
    return f"🚨 {alert.alertname} · {alert.namespace}/{alert.pod or '-'} · incident {iid}"


def format_message(incident_id: str, alert: Alert, d: Diagnosis, verified: bool) -> str:
    quotes = [f"```\n{q[:300]}\n```" for q in d.quotes[:3]]
    head = f"{_header(incident_id, alert)}\nCategory: {d.category} · Verified: {'✅' if verified else '⚠️ unverified'}\n"
    tail = f"\nProposed action: {d.action} {(d.target or '')[:100]} (approval coming in a later version)".replace("  ", " ")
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


def post_message(token: str, channel_id: str, content: str) -> None:
    r = httpx.post(
        f"https://discord.com/api/v10/channels/{channel_id}/messages",
        headers={"Authorization": f"Bot {token}"}, json={"content": content, "allowed_mentions": {"parse": []}}, timeout=10,
    )
    r.raise_for_status()


def process_entry(fields: dict, graph, r, post: Callable[[str], None], callbacks: list | None = None) -> str:
    iid = uuid.uuid4().hex[:12]
    raw = fields.get("alert", fields.get(b"alert"))
    try:
        alert = Alert.model_validate_json(raw)
    except Exception as e:  # malformed entry: record it, nothing to post about
        log.exception("bad stream entry")
        try:
            r.hset(f"incident:{iid}", mapping={"status": "failed", "error": f"bad entry: {e}"[:500]})
        except Exception:
            log.exception("could not store incident %s", iid)
        return iid
    key = f"incident:{iid}"
    try:
        s = graph.invoke({"incident_id": iid, "alert": alert},
                         config={"callbacks": callbacks or [], "metadata": {"incident_id": iid}})
        d = s["diagnosis"]
        fields_out = {
            "status": "diagnosed", "category": d.category, "action": d.action, "target": d.target or "",
            "verified": int(s["verified"]), "root_cause": d.root_cause,
            "alert_json": alert.model_dump_json(), "diagnosis_json": d.model_dump_json(),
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
        r.hset(key, mapping=fields_out)
    except Exception:
        log.exception("could not store incident %s", iid)
    return iid
