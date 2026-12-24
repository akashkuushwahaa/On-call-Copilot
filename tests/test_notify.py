from types import SimpleNamespace
from unittest.mock import Mock

from copilot.models import Alert, Diagnosis
from copilot.notify import format_failure, format_message, process_entry

ALERT = Alert(fingerprint="f", alertname="A", namespace="n", pod="orders-1", labels={}, annotations={}, starts_at="t")
D_NONE = Diagnosis(category="unknown", root_cause="r", quotes=[], action="none", target=None)


def G(values=None, next=(), **kw):  # graph whose checkpoint for the thread is empty unless given
    return Mock(get_state=Mock(return_value=SimpleNamespace(values=values or {}, next=next)), **kw)


def test_message_fits_discord_limit_with_huge_quotes():
    d = Diagnosis(category="oom", root_cause="r" * 500, quotes=["q" * 5000] * 3, action="restart", target="orders-x")
    m = format_message("abc", ALERT, d, True)
    assert len(m) <= 2000 and "Root cause" in m and "```" in m


def test_huge_root_cause_still_fits():
    d = Diagnosis(category="oom", root_cause="r" * 5000, quotes=["q"] * 3, action="restart", target="x")
    assert len(format_message("abc", ALERT, d, True)) <= 2000


def test_unverified_is_flagged():
    assert "unverified" in format_message("abc", ALERT, D_NONE, False)


def test_failure_message_capped():
    assert len(format_failure("abc", ALERT, "e" * 5000)) <= 2000


def test_llm_failure_posts_failure_and_marks_incident(fake_redis):
    posted = []
    graph = G(invoke=Mock(side_effect=RuntimeError("429 RESOURCE_EXHAUSTED")))
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append)
    assert fake_redis.hget(f"incident:{iid}", "status") == b"failed" and "429" in posted[0]


def test_failure_post_error_does_not_raise_and_bytes_fields(fake_redis):
    graph = G(invoke=Mock(side_effect=RuntimeError("boom")))
    def bad(_): raise OSError("discord down")
    iid = process_entry({b"alert": ALERT.model_dump_json().encode()}, graph, fake_redis, bad)
    assert fake_redis.hget(f"incident:{iid}", "status") == b"failed"


def test_success_writes_incident_hash(fake_redis):
    d = Diagnosis(category="oom", root_cause="r", quotes=["q"], action="restart", target="orders-1")
    graph = G(invoke=Mock(return_value={"diagnosis": d, "verified": True}))
    posted = []
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append, callbacks=["cb"])
    h = fake_redis.hgetall(f"incident:{iid}")
    assert h[b"status"] == b"diagnosed" and h[b"category"] == b"oom" and h[b"verified"] == b"1"
    assert graph.invoke.call_args.kwargs["config"]["callbacks"] == ["cb"]
    assert posted == []  # success post happens in the graph's notify node


def test_hset_failure_on_success_path_neither_raises_nor_posts(fake_redis, monkeypatch):
    d = Diagnosis(category="oom", root_cause="r", quotes=[], action="none", target=None)
    graph = G(invoke=Mock(return_value={"diagnosis": d, "verified": True}))
    def bad(*a, **k): raise OSError("redis down")
    monkeypatch.setattr(fake_redis, "hset", bad)
    posted = []
    process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append)
    assert posted == []


def test_huge_root_cause_keeps_first_quote():
    d = Diagnosis(category="oom", root_cause="r" * 5000, quotes=["first-quote", "q2", "q3"], action="restart", target="t" * 5000)
    m = format_message("abc", ALERT, d, True)
    assert len(m) <= 2000 and "first-quote" in m


def test_post_disables_mentions(monkeypatch):
    from copilot.notify import post_message
    post = Mock()
    post.return_value.json.return_value = {"id": "m1"}
    monkeypatch.setattr("copilot.notify.httpx.post", post)
    post_message("tok", "chan", "@everyone hi")
    assert post.call_args.kwargs["json"] == {"content": "@everyone hi", "allowed_mentions": {"parse": []}}


def test_post_with_buttons_and_reply(monkeypatch):
    from copilot.notify import buttons, post_message
    post = Mock()
    post.return_value.json.return_value = {"id": "m42"}
    monkeypatch.setattr("copilot.notify.httpx.post", post)
    assert post_message("tok", "chan", "hi", components=buttons("i1"), reply_to="m1") == "m42"
    j = post.call_args.kwargs["json"]
    assert j["components"] == buttons("i1") and j["message_reference"] == {"message_id": "m1"}
    assert j["allowed_mentions"] == {"parse": []}
    ids = [b["custom_id"] for b in j["components"][0]["components"]]
    assert ids == ["oc:approve:i1", "oc:reject:i1"]


def test_format_message_says_approval_window():
    d = Diagnosis(category="oom", root_cause="r", quotes=[], action="restart", target="orders")
    assert format_message("abc", ALERT, d, True).endswith("Proposed action: restart orders — approve within 30 min")
    assert format_message("abc", ALERT, D_NONE, True).endswith("Proposed action: none")


def test_format_outcome_per_status():
    from copilot.notify import format_outcome
    s = {"action_result": "rolled back orders", "approver": "bob"}
    assert format_outcome({**s, "outcome": "resolved"}) == "✅ rolled back orders; alert cleared"
    assert format_outcome({**s, "outcome": "still_firing"}, 10) == "⚠️ rolled back orders; alert still firing after 10 min"
    assert format_outcome({**s, "outcome": "action_failed", "action_result": "boom"}) == "❌ action failed: boom"
    assert format_outcome({**s, "outcome": "rejected"}) == "Rejected by bob, no change made"
    assert format_outcome({**s, "outcome": "expired"}) == "Approval expired, no change made"


def test_format_outcome_unknown():
    from copilot.notify import format_outcome
    assert "unknown outcome" in format_outcome({"outcome": "weird"})


def test_process_entry_stores_eval_fields(fake_redis):
    from conftest import EV

    from copilot.models import Evidence, Triage
    d = Diagnosis(category="oom", root_cause="r", quotes=[], action="none", target=None)
    raw = d.model_copy(update={"quotes": ["fake"]})
    st = {"diagnosis": d, "diagnosis_raw": raw, "verified": False, "evidence": EV,
          "triage": Triage(category="oom", confidence=0.5)}
    iid = process_entry({"alert": ALERT.model_dump_json()}, G(invoke=Mock(return_value=st)), fake_redis, lambda _: None)
    h = fake_redis.hgetall(f"incident:{iid}")
    assert Evidence.model_validate_json(h[b"evidence_json"]) == EV
    assert Triage.model_validate_json(h[b"triage_json"]).category == "oom"
    assert Diagnosis.model_validate_json(h[b"diagnosis_raw_json"]).quotes == ["fake"]
    assert float(h[b"diagnosed_at"]) > 0


def test_missing_eval_fields_never_fail_the_incident(fake_redis):
    d = Diagnosis(category="oom", root_cause="r", quotes=["q"], action="restart", target="orders-1")
    st = {"diagnosis": d, "verified": True, "__interrupt__": [1]}  # no diagnosis_raw/triage/evidence
    posted = []
    iid = process_entry({"alert": ALERT.model_dump_json()}, G(invoke=Mock(return_value=st)), fake_redis, posted.append)
    h = fake_redis.hgetall(f"incident:{iid}")
    assert h[b"status"] == b"awaiting_approval" and h[b"diagnosis_raw_json"] == b"" and posted == []
    from copilot.approvals import KEY
    assert fake_redis.zscore(KEY, iid) is not None


def test_incident_id_derives_from_entry_id(fake_redis):
    import hashlib
    graph = G(invoke=Mock(side_effect=RuntimeError("x")))
    a = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, lambda _: None, entry_id=b"1-0")
    fake_redis.flushall()
    b = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, lambda _: None, entry_id="1-0")
    assert a == b == hashlib.sha1(b"1-0").hexdigest()[:12]


def test_replay_of_recorded_incident_is_skipped(fake_redis):
    import hashlib
    fake_redis.hset(f"incident:{hashlib.sha1(b'1-0').hexdigest()[:12]}", "status", "diagnosed")
    graph, posted = G(invoke=Mock()), []
    process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append, entry_id=b"1-0")
    graph.invoke.assert_not_called()
    assert posted == []


def _checkpoint():
    from copilot.models import Triage
    d = Diagnosis(category="oom", root_cause="r", quotes=[], action="restart", target="orders-1")
    return {"diagnosis": d, "verified": True, "triage": Triage(category="oom", confidence=0.5), "message_id": "m1"}


def test_replay_before_notify_invokes_normally(fake_redis):
    vals = {k: v for k, v in _checkpoint().items() if k != "message_id"}
    graph = G(values=vals, next=("notify",), invoke=Mock(return_value={**_checkpoint(), "__interrupt__": [1]}))
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, lambda _: None, entry_id=b"1-0")
    graph.invoke.assert_called_once()
    assert fake_redis.hget(f"incident:{iid}", "status") == b"awaiting_approval"


def test_replay_after_crash_at_approval_recovers_without_repost(fake_redis):
    from copilot.approvals import KEY
    graph, posted = G(values=_checkpoint(), next=("approval",), invoke=Mock()), []
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append, entry_id=b"1-0")
    graph.invoke.assert_not_called()
    assert posted == []
    h = fake_redis.hgetall(f"incident:{iid}")
    assert h[b"status"] == b"awaiting_approval" and h[b"category"] == b"oom" and h[b"triage_json"]
    assert fake_redis.zscore(KEY, iid) is not None


def test_replay_after_crash_when_graph_finished_recovers_without_repost(fake_redis):
    from copilot.approvals import KEY
    graph, posted = G(values=_checkpoint(), next=(), invoke=Mock()), []
    iid = process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append, entry_id=b"1-0")
    graph.invoke.assert_not_called()
    assert posted == [] and fake_redis.hget(f"incident:{iid}", "status") == b"diagnosed"
    assert fake_redis.zscore(KEY, iid) is None


def test_register_failure_marks_failed_and_posts(fake_redis, monkeypatch):
    from copilot.approvals import KEY, register
    def bad(*a, **k):
        register(*a, **k)  # the write lands, the reply is lost
        raise OSError("redis down")
    monkeypatch.setattr("copilot.notify.register", bad)
    st = {**_checkpoint(), "__interrupt__": [1]}
    posted = []
    iid = process_entry({"alert": ALERT.model_dump_json()}, G(invoke=Mock(return_value=st)), fake_redis, posted.append)
    h = fake_redis.hgetall(f"incident:{iid}")
    assert h[b"status"] == b"failed" and b"approval could not be registered" in h[b"error"]
    assert posted == [format_failure(iid, ALERT, "approval could not be registered; no action will be taken")]
    assert fake_redis.zscore(KEY, iid) is None


def test_replay_after_crash_between_hash_and_register_reregisters(fake_redis):
    import hashlib
    import time

    from copilot.approvals import KEY
    iid = hashlib.sha1(b"1-0").hexdigest()[:12]
    fake_redis.hset(f"incident:{iid}", mapping={"status": "awaiting_approval", "diagnosed_at": time.time()})
    graph, posted = G(values=_checkpoint(), next=("approval",), invoke=Mock()), []
    process_entry({"alert": ALERT.model_dump_json()}, graph, fake_redis, posted.append, entry_id=b"1-0")
    graph.invoke.assert_not_called()
    assert posted == [] and fake_redis.zscore(KEY, iid) > time.time()
