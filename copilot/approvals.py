"""Pending approvals: members of the `approvals` zset, scored by deadline. ZREM picks the single winner."""
import json
import logging
import time
from typing import Literal

from langgraph.types import Command

log = logging.getLogger(__name__)
KEY = "approvals"
INCIDENT_TTL_S = 604800
DECIDED = {"approve": "approved", "reject": "rejected", "timeout": "expired"}


def register(r, iid: str, deadline: float) -> None:
    r.zadd(KEY, {iid: deadline})


def claim(r, iid: str, now: float) -> Literal["ok", "handled", "expired"]:
    score = r.zscore(KEY, iid)
    if score is None:
        return "handled"
    if score < now:
        return "expired"  # left in place: the sweep owns it
    return "ok" if r.zrem(KEY, iid) == 1 else "handled"


def sweep_expired(r, now: float) -> list[str]:
    ids = [m.decode() if isinstance(m, bytes) else m for m in r.zrangebyscore(KEY, "-inf", now)]
    return [i for i in ids if r.zrem(KEY, i) == 1]


def audit(r, iid: str, event: str, actor: str = "", detail: str = "") -> None:
    r.lpush("audit", json.dumps({"ts": time.time(), "incident": iid, "event": event, "actor": actor, "detail": detail}))
    r.ltrim("audit", 0, 999)


def resume(graph, r, iid: str, decision: Literal["approve", "reject", "timeout"], actor: str,
           callbacks: list | None = None, metadata: dict | None = None) -> str:
    """Caller must have won claim() (or the sweep) for iid."""
    decided = DECIDED[decision]  # unknown decision: fail before the graph runs
    config = {"configurable": {"thread_id": iid}, "callbacks": callbacks or [],
              "metadata": {"incident_id": iid, "langfuse_session_id": iid, **(metadata or {})}}
    audited = False
    try:
        if "approval" not in graph.get_state(config).next:  # unknown/finished thread would re-run from START
            raise ValueError(f"incident {iid} is not waiting for approval")
        audit(r, iid, decided, actor)  # before the write: a crash mid-invoke must not lose the decision
        audited = True
        st = graph.invoke(Command(resume={"decision": decision, "actor": actor}), config=config)
    except Exception as e:  # claim is spent: end the incident, never leave it awaiting_approval
        log.exception("resume failed for %s", iid)
        why = f"resume failed: {e}"[:500]
        try:
            cur = r.hget(f"incident:{iid}", "status")
            if cur is not None and cur != b"awaiting_approval":  # terminal already: a late/second resume must not rewrite it
                log.warning("incident %s already %s; leaving it", iid, cur)
                return "failed"
            r.hset(f"incident:{iid}", mapping={"status": "failed", "approver": actor, "error": why})
            r.expire(f"incident:{iid}", INCIDENT_TTL_S)
        except Exception:
            log.exception("could not mark incident %s failed", iid)
        try:
            if not audited:
                audit(r, iid, decided, actor, "" if decision == "approve" else why)
            if decision == "approve":  # the approved write may or may not have run
                audit(r, iid, "action_failed", actor, why)
        except Exception:
            log.exception("could not audit incident %s", iid)
        return "failed"
    outcome, result = st["outcome"], st.get("action_result", "")
    if outcome == "action_failed":
        audit(r, iid, "action_failed", actor, result)
    elif outcome in ("resolved", "still_firing"):
        audit(r, iid, "executed", actor, result)
        audit(r, iid, outcome)
    key = f"incident:{iid}"
    r.hset(key, mapping={"status": outcome, "approver": actor, "action_result": result})
    r.expire(key, INCIDENT_TTL_S)
    if outcome == "resolved":  # let the next firing of this alert through instead of waiting out the dedupe TTL
        try:
            r.delete(f"dedupe:{st['alert'].fingerprint}")
        except Exception:
            log.exception("could not clear dedupe for %s", iid)
    return outcome
