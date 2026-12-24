import logging
from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from copilot.llm import diagnose, triage
from copilot.models import Alert, Diagnosis, Evidence, Triage
from copilot.verify import verify

log = logging.getLogger(__name__)

TRIAGE_MIN_CONFIDENCE = 0.5


def _model_name(llm) -> str:
    return getattr(llm, "model", None) or getattr(llm, "model_name", None) or type(llm).__name__


class IncidentState(TypedDict, total=False):
    incident_id: str
    alert: Alert
    triage: Triage
    evidence: Evidence
    diagnosis: Diagnosis
    diagnosis_raw: Diagnosis  # as the model wrote it; verify never touches it
    verified: bool
    message_id: str | None
    decision: str
    approver: str
    outcome: str
    action_result: str


def build_graph(triage_llm, diagnose_llm, gather_fn: Callable[[Alert], Evidence],
                notify_fn: Callable[[IncidentState], str | None], act_fn: Callable[[Alert, Diagnosis], str],
                recheck_fn: Callable[[Alert], bool], report_fn: Callable[[IncidentState], None], checkpointer):
    def verify_node(s):
        d, ok = verify(s["diagnosis"], s["evidence"], s["alert"])
        return {"diagnosis": d, "verified": ok}

    def approval_node(s):
        # Re-runs from the top on resume: nothing above interrupt() may have side effects.
        d = s["diagnosis"]
        got = interrupt({"incident_id": s["incident_id"], "action": d.action, "target": d.target})
        decision = got.get("decision")
        update = {"decision": decision, "approver": got.get("actor", "")}
        if decision != "approve":  # anything else fails closed
            update["outcome"] = "rejected" if decision == "reject" else "expired"
        return update

    def execute_node(s):
        try:
            return {"outcome": "executing", "action_result": act_fn(s["alert"], s["diagnosis"])}
        except Exception as e:  # refused or failed write: report it, never retry
            log.exception("action failed for %s", s["incident_id"])
            return {"outcome": "action_failed", "action_result": str(e)[:500] or type(e).__name__}

    def recheck_node(s):
        try:
            ok = recheck_fn(s["alert"])
        except Exception:  # can't tell: never claim resolved
            log.exception("recheck failed for %s", s["incident_id"])
            ok = False
        return {"outcome": "resolved" if ok else "still_firing"}

    def report_node(s):
        try:
            report_fn(s)
        except Exception:  # the outcome is already in state; a Discord blip must not lose it
            log.exception("report failed for %s", s["incident_id"])
        return {}

    g = StateGraph(IncidentState)
    def triage_node(s):
        llm = triage_llm
        t = triage(s["alert"], llm)
        # spec §7.2: triage model down or unsure -> the big model, whose answer is kept as is
        if (t.category == "unknown" or t.confidence < TRIAGE_MIN_CONFIDENCE) and llm is not diagnose_llm:
            log.warning("triage by %s was %s (%s), using the big model", _model_name(llm), t.category, t.confidence)
            llm = diagnose_llm
            t = triage(s["alert"], llm)
        log.info("triage by %s: %s (%s)", _model_name(llm), t.category, t.confidence)
        return {"triage": t}

    g.add_node("triage", triage_node)
    g.add_node("gather_evidence", lambda s: {"evidence": gather_fn(s["alert"])})
    def diagnose_node(s):
        d = diagnose(s["alert"], s["triage"], s["evidence"], diagnose_llm)
        return {"diagnosis": d, "diagnosis_raw": d}

    g.add_node("diagnose", diagnose_node)
    g.add_node("verify", verify_node)
    g.add_node("notify", lambda s: {"message_id": notify_fn(s)})
    g.add_node("approval", approval_node)
    g.add_node("execute", execute_node)
    g.add_node("recheck", recheck_node)
    g.add_node("report", report_node)
    names = ["triage", "gather_evidence", "diagnose", "verify", "notify"]
    for a, b in zip([START, *names], names):
        g.add_edge(a, b)
    g.add_conditional_edges("notify", lambda s: "approval" if s["diagnosis"].action != "none" else END, ["approval", END])
    g.add_conditional_edges("approval", lambda s: "execute" if s["decision"] == "approve" else "report", ["execute", "report"])
    g.add_conditional_edges("execute", lambda s: "recheck" if s["outcome"] == "executing" else "report", ["recheck", "report"])
    g.add_edge("recheck", "report")
    g.add_edge("report", END)
    return g.compile(checkpointer=checkpointer)
