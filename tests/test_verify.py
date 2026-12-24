from typing import get_args

from conftest import EV

from copilot.models import Alert, Category, Diagnosis, Evidence, EvidenceItem
from copilot.verify import ALLOWED_ACTIONS, quote_hits, verify

A = Alert(fingerprint="f", alertname="A", namespace="demo", pod="orders-1", labels={}, annotations={}, starts_at="t")


def d(**kw):
    return Diagnosis(**{"category": "bad_deploy_crash", "root_cause": "x", "quotes": ["Error: DATABASE_URL is not set"], "action": "rollback", "target": "orders", **kw})


def test_verbatim_quote_after_normalizing_is_kept():
    out, ok = verify(d(), EV, A)
    assert ok and out.quotes == ["Error: DATABASE_URL is not set"] and out.action == "rollback"


def test_paraphrase_is_dropped_and_action_downgraded():
    out, ok = verify(d(quotes=["the database url env var is missing"]), EV, A)
    assert not ok and out.quotes == [] and out.action == "none"


def test_quote_shorter_than_8_chars_is_dropped():
    _, ok = verify(d(quotes=["Error"]), EV, A)
    assert not ok


def test_action_not_allowed_for_category_becomes_none():
    out, ok = verify(d(action="scale_up"), EV, A)
    assert ok and out.action == "none"


def test_action_without_target_becomes_none():
    out, _ = verify(d(target=None), EV, A)
    assert out.action == "none"


def test_escalate_categories_allow_no_action():
    for c in ("slow_dependency", "disk_pressure", "unknown"):
        assert ALLOWED_ACTIONS[c] == frozenset()


def test_quote_must_match_within_one_item_not_across_sources():
    ev = Evidence(items=[EvidenceItem(source="pod/orders-1", text="phase=Running"),
                         EvidenceItem(source="logs/orders-1", text="booting service")])
    _, ok = verify(d(quotes=["[pod/orders-1] phase=Running booting service"]), ev, A); assert not ok
    _, ok = verify(d(quotes=["Running\n[logs/orders-1] booting"]), ev, A); assert not ok


def test_rollback_target_must_be_alerting_deployment():
    ev = Evidence(items=[*EV.items, EvidenceItem(source="rollouts/orders", text="rev 2 image=x")])
    assert verify(d(target="orders"), ev, A)[0].action == "rollback"
    assert verify(d(target="postgres"), ev, A)[0].action == "none"


def test_scale_up_target_must_be_listed_deployment():
    ev = Evidence(items=[EvidenceItem(source="logs/orders-1", text="connect to inventory refused"),
                         EvidenceItem(source="deployments/demo", text="orders ready=1/1\ninventory ready=0/0")])
    dd = d(category="dependency_down", action="scale_up", quotes=["connect to inventory refused"])
    assert verify(dd.model_copy(update={"target": "inventory"}), ev, A)[0].action == "scale_up"
    assert verify(dd.model_copy(update={"target": "kube-dns"}), ev, A)[0].action == "none"


def test_restart_target_must_be_alerting_pod():
    dd = d(category="oom", action="restart")
    assert verify(dd.model_copy(update={"target": "orders-1"}), EV, A)[0].action == "restart"
    assert verify(dd.model_copy(update={"target": "postgres-0"}), EV, A)[0].action == "none"


def test_allowed_actions_covers_every_category():
    assert set(ALLOWED_ACTIONS) == set(get_args(Category))


def test_scale_up_refuses_healthy_unrelated_deployment_allows_alerting_and_underreplicated():
    ev = Evidence(items=[EvidenceItem(source="logs/orders-1", text="connect to inventory refused"),
                         EvidenceItem(source="rollouts/orders", text="rev 2 image=x"),
                         EvidenceItem(source="deployments/demo", text="orders ready=1/1\npostgres ready=1/1\ninventory ready=0/0\nweb ready=1/2")])
    dd = d(category="dependency_down", action="scale_up", quotes=["connect to inventory refused"])
    for t, want in [("postgres", "none"), ("inventory", "scale_up"), ("web", "scale_up"), ("orders", "scale_up")]:
        assert verify(dd.model_copy(update={"target": t}), ev, A)[0].action == want, t


def test_tagged_quote_with_real_text_is_kept():
    q = "[logs/orders-68679759d-hz9rl] Error: DATABASE_URL is not set"
    out, ok = verify(d(quotes=[q]), EV, A)
    assert ok and out.quotes == [q] and out.action == "rollback"


def test_tagged_quote_with_fake_text_is_rejected():
    out, ok = verify(d(quotes=["[logs/orders-1] the database url is missing"]), EV, A)
    assert not ok and out.action == "none"


def test_tag_only_and_short_remainder_quotes_are_rejected():
    for q in ("[logs/x]", "[x] ab"):
        assert not quote_hits(q, ["[logs/x] ab and more text"]), q


def test_rollback_needs_cluster_evidence_but_restart_does_not():
    ev = Evidence(items=[EvidenceItem(source="alert/A", text="orders keeps crash looping"),
                         EvidenceItem(source="rollouts/orders", text="rev 2 image=orders:bad")])
    q = ["orders keeps crash looping"]
    out, ok = verify(d(quotes=q), ev, A)
    assert ok and out.quotes == q and out.action == "none"
    assert verify(d(quotes=[*q, "rev 2 image=orders:bad"]), ev, A)[0].action == "rollback"
    assert verify(d(category="oom", action="restart", target="orders-1", quotes=q), ev, A)[0].action == "restart"


def test_events_unavailable_placeholder_is_not_evidence():
    ev = Evidence(items=[EvidenceItem(source="events/demo", text="(events unavailable)"),
                         EvidenceItem(source="rollouts/orders", text="rev 2 image=orders:bad")])
    out, ok = verify(d(quotes=["(events unavailable)"]), ev, A)
    assert not ok and out.quotes == [] and out.action == "none"
