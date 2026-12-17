from conftest import EV

from copilot.graph import build_graph
from copilot.models import Alert, Diagnosis, Triage


class Stub:
    def __init__(self, quote):
        self.quote = quote

    def with_structured_output(self, schema):
        out = (
            Triage(category="bad_deploy_crash", confidence=0.9) if schema is Triage
            else Diagnosis(category="bad_deploy_crash", root_cause="missing env", quotes=[self.quote], action="rollback", target="orders")
        )
        return type("R", (), {"invoke": lambda _s, _m, **kw: out})()


ALERT = Alert(fingerprint="f", alertname="A", namespace="n", pod="orders-1", labels={}, annotations={}, starts_at="t")


def run(quote):
    seen = []
    g = build_graph(Stub("x"), Stub(quote), lambda a: EV, seen.append)
    return g.invoke({"incident_id": "i1", "alert": ALERT}), seen


def test_graph_runs_end_to_end_and_notifies_verified():
    st, seen = run("Error: DATABASE_URL is not set")
    assert st["verified"] is True and st["diagnosis"].action == "rollback" and len(seen) == 1


def test_graph_downgrades_hallucinated_quote():
    st, seen = run("this text was never in the logs")
    assert st["verified"] is False and seen[0]["diagnosis"].action == "none"
