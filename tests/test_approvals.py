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


def test_resume_failure_marks_incident_failed(fake_redis):
    graph = MagicMock()
    graph.get_state.return_value.next = ("approval",)
    graph.invoke.side_effect = ConnectionError("checkpointer down")
    assert resume(graph, fake_redis, "i1", "approve", "alice") == "failed"
    h = fake_redis.hgetall("incident:i1")
    assert h[b"status"] == b"failed" and b"checkpointer down" in h[b"error"]
    e = json.loads(fake_redis.lindex("audit", 0))
    assert e["event"] == "action_failed" and e["actor"] == "alice" and "checkpointer down" in e["detail"]
