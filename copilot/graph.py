from collections.abc import Callable
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from copilot.llm import diagnose, triage
from copilot.models import Alert, Diagnosis, Evidence, Triage
from copilot.verify import verify


class IncidentState(TypedDict, total=False):
    incident_id: str
    alert: Alert
    triage: Triage
    evidence: Evidence
    diagnosis: Diagnosis
    verified: bool


def build_graph(triage_llm, diagnose_llm, gather_fn: Callable[[Alert], Evidence],
                notify_fn: Callable[[IncidentState], None]):
    def verify_node(s):
        d, ok = verify(s["diagnosis"], s["evidence"], s["alert"])
        return {"diagnosis": d, "verified": ok}

    def notify_node(s):
        notify_fn(s)
        return {}

    g = StateGraph(IncidentState)
    g.add_node("triage", lambda s: {"triage": triage(s["alert"], triage_llm)})
    g.add_node("gather_evidence", lambda s: {"evidence": gather_fn(s["alert"])})
    g.add_node("diagnose", lambda s: {"diagnosis": diagnose(s["alert"], s["triage"], s["evidence"], diagnose_llm)})
    g.add_node("verify", verify_node)
    g.add_node("notify", notify_node)
    names = ["triage", "gather_evidence", "diagnose", "verify", "notify"]
    for a, b in zip([START, *names], [*names, END]):
        g.add_edge(a, b)
    return g.compile()
