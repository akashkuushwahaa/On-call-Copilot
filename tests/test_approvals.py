import json
import threading
from unittest.mock import MagicMock

from copilot.approvals import audit, claim, register, resume, sweep_expired


def test_claim_is_single_use(fake_redis):
    register(fake_redis, "i1", 1000)
    assert claim(fake_redis, "i1", 10) == "ok"
    assert claim(fake_redis, "i1", 10) == "handled"


def test_claim_after_deadline_is_expired_and_sweep_takes_it(fake_redis):
    register(fake_redis, "i1", 100)
    assert claim(fake_redis, "i1", 200) == "expired"
    assert sweep_expired(fake_redis, 200) == ["i1"]
    assert sweep_expired(fake_redis, 200) == []


def test_concurrent_claim_and_sweep_only_one_wins(fake_redis, monkeypatch):
    register(fake_redis, "i1", 100)
    # Worst case: both read the member before either removes it; ZREM must pick one winner.
    barrier, real = threading.Barrier(2, timeout=5), fake_redis.zrem
    def zrem(*a):
        barrier.wait()
        return real(*a)
    monkeypatch.setattr(fake_redis, "zrem", zrem)
    got = {}
    t1 = threading.Thread(target=lambda: got.update(claim=claim(fake_redis, "i1", 100)))
    t2 = threading.Thread(target=lambda: got.update(sweep=sweep_expired(fake_redis, 100)))
    t1.start(), t2.start(), t1.join(), t2.join()
    assert (got["claim"] == "ok") != (got["sweep"] == ["i1"])
    assert got["claim"] in ("ok", "handled") and got["sweep"] in ([], ["i1"])


def test_audit_is_capped(fake_redis):
    for i in range(1005):
        audit(fake_redis, f"i{i}", "proposed")
    assert fake_redis.llen("audit") == 1000


def _audit(r):
    return [json.loads(x) for x in reversed(r.lrange("audit", 0, -1))]


def _paused_graph(**kw):
    graph = MagicMock(**kw)
    graph.get_state.return_value.next = ("approval",)
    return graph


def test_resume_failure_on_approve_audits_decision_then_failure(fake_redis):
    graph = _paused_graph()
    graph.invoke.side_effect = ConnectionError("checkpointer down")
    assert resume(graph, fake_redis, "i1", "approve", "alice") == "failed"
    h = fake_redis.hgetall("incident:i1")
    assert h[b"status"] == b"failed" and b"checkpointer down" in h[b"error"]
    a = _audit(fake_redis)
    assert [(e["event"], e["actor"]) for e in a] == [("approved", "alice"), ("action_failed", "alice")]
    assert "checkpointer down" in a[1]["detail"]


def test_resume_failure_on_reject_never_audits_action_failed(fake_redis):
    graph = _paused_graph()
    graph.invoke.side_effect = ConnectionError("checkpointer down")
    assert resume(graph, fake_redis, "i1", "reject", "bob") == "failed"
    assert fake_redis.hget("incident:i1", "status") == b"failed"
    a = _audit(fake_redis)
    assert [(e["event"], e["actor"]) for e in a] == [("rejected", "bob")]  # decision audited before invoke; the error is on the incident hash


def test_get_state_failure_still_ends_incident(fake_redis):
    graph = MagicMock()
    graph.get_state.side_effect = ConnectionError("redis down")
    assert resume(graph, fake_redis, "i1", "timeout", "timeout") == "failed"
    assert fake_redis.hget("incident:i1", "status") == b"failed"
    assert [e["event"] for e in _audit(fake_redis)] == ["expired"] and graph.invoke.call_count == 0


def test_decision_audited_before_invoke_even_if_invoke_raises(fake_redis):
    graph = _paused_graph()
    seen = []
    graph.invoke.side_effect = lambda *a, **k: (seen.append([e["event"] for e in _audit(fake_redis)]), 1 / 0)
    resume(graph, fake_redis, "i1", "approve", "alice")
    assert seen == [["approved"]]
    assert [e["event"] for e in _audit(fake_redis)] == ["approved", "action_failed"]


def test_resolved_clears_dedupe(fake_redis):
    from copilot.models import Alert
    alert = Alert(fingerprint="fp", alertname="A", namespace="n", pod="p", labels={}, annotations={}, starts_at="t")
    for outcome, left in (("resolved", 0), ("still_firing", 1)):
        fake_redis.set("dedupe:fp", 1)
        graph = _paused_graph()
        graph.invoke.return_value = {"outcome": outcome, "action_result": "ok", "alert": alert}
        assert resume(graph, fake_redis, "i1", "approve", "alice") == outcome
        assert fake_redis.exists("dedupe:fp") == left
