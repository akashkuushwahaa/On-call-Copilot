from copilot.bot import authorize

NO_ROLE = "approvals are disabled (no approver role configured)"


def test_authorize_accepts_approver_on_bot_message():
    assert authorize("oc:approve:abc123", 7, 7, [5, 9], "9") == ("approve", "abc123")
    assert authorize("oc:reject:abc123", 7, 7, [9], "9") == ("reject", "abc123")


def test_authorize_refuses():
    assert authorize("other:approve:x", 7, 7, [9], "9") == "not a copilot button"
    assert authorize("oc:nuke:x", 7, 7, [9], "9") == "not a copilot button"
    assert authorize("oc:approve:x", 8, 7, [9], "9") == "not from this bot"
    assert authorize("oc:approve:x", 7, 7, [9], None) == NO_ROLE
    assert authorize("oc:approve:x", 7, 7, [5], "9") == "you need the approver role"


def test_redis_serde_revives_state_types_strictly(caplog):
    from copilot.main import make_serde
    from copilot.models import Diagnosis
    s, d = make_serde(), Diagnosis(category="oom", root_cause="r", quotes=[], action="none", target=None)
    assert s._revive_if_needed(s.loads_typed(s.dumps_typed({"d": d}))) == {"d": d}
    assert "allowlist" not in caplog.text
