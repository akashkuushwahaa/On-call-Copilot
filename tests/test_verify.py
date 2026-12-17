from copilot.models import Diagnosis, Evidence, EvidenceItem
from copilot.verify import ALLOWED_ACTIONS, verify

EV = Evidence(items=[EvidenceItem(source="logs/orders", text="Error: \x1b[31mDATABASE_URL\x1b[0m   is not set\nexiting with code 1")])


def d(**kw):
    return Diagnosis(**{"category": "bad_deploy_crash", "root_cause": "x", "quotes": ["Error: DATABASE_URL is not set"], "action": "rollback", "target": "orders", **kw})


def test_verbatim_quote_after_normalizing_is_kept():
    out, ok = verify(d(), EV)
    assert ok and out.quotes == ["Error: DATABASE_URL is not set"] and out.action == "rollback"


def test_paraphrase_is_dropped_and_action_downgraded():
    out, ok = verify(d(quotes=["the database url env var is missing"]), EV)
    assert not ok and out.quotes == [] and out.action == "none"


def test_quote_shorter_than_8_chars_is_dropped():
    _, ok = verify(d(quotes=["Error"]), EV)
    assert not ok


def test_action_not_allowed_for_category_becomes_none():
    out, ok = verify(d(action="scale_up"), EV)
    assert ok and out.action == "none"


def test_action_without_target_becomes_none():
    out, _ = verify(d(target=None), EV)
    assert out.action == "none"


def test_escalate_categories_allow_no_action():
    for c in ("slow_dependency", "disk_pressure", "unknown"):
        assert ALLOWED_ACTIONS[c] == frozenset()
