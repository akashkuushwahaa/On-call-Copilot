import threading
from types import SimpleNamespace
from unittest.mock import Mock

from copilot.intake import enqueue
from copilot.models import Alert
from copilot.worker import run_worker

ALERT = Alert(fingerprint="f", alertname="A", namespace="n", pod="p", labels={}, annotations={}, starts_at="t")


def G(**kw):
    return Mock(get_state=Mock(return_value=SimpleNamespace(values={}, next=())), **kw)


def test_worker_processes_and_acks(fake_redis):
    enqueue(fake_redis, ALERT, 60)
    stop = threading.Event()
    def invoke(*a, **k):
        stop.set()
        raise RuntimeError("x")  # failure path must still ack
    graph = G(invoke=Mock(side_effect=invoke))
    run_worker(fake_redis, graph, lambda _: None, stop)
    assert graph.invoke.call_count == 1
    assert fake_redis.xpending("alerts", "copilot")["pending"] == 0


def test_worker_survives_xgroup_create_connection_error(fake_redis, monkeypatch):
    import redis
    real, calls = fake_redis.xgroup_create, []
    def flaky(*a, **k):
        calls.append(1)
        if len(calls) == 1:
            raise redis.ConnectionError("not ready")
        return real(*a, **k)
    monkeypatch.setattr(fake_redis, "xgroup_create", flaky)
    enqueue(fake_redis, ALERT, 60)
    stop = threading.Event()
    def invoke(*a, **k):
        stop.set()
        raise RuntimeError("x")
    graph = G(invoke=Mock(side_effect=invoke))
    run_worker(fake_redis, graph, lambda _: None, stop)
    assert len(calls) == 2 and graph.invoke.call_count == 1
    assert fake_redis.xpending("alerts", "copilot")["pending"] == 0


def test_non_redis_exception_still_acks_and_loop_continues(fake_redis, monkeypatch):
    for fp in ("a", "b"):
        enqueue(fake_redis, ALERT.model_copy(update={"fingerprint": fp}), 60)
    stop, seen = threading.Event(), []
    def boom(*a, **k):
        seen.append(1)
        if len(seen) == 2:
            stop.set()
        raise ValueError("bug")
    monkeypatch.setattr("copilot.worker.process_entry", boom)
    run_worker(fake_redis, Mock(), lambda _: None, stop)
    assert len(seen) == 2 and fake_redis.xpending("alerts", "copilot")["pending"] == 0


def test_worker_recovers_entry_pending_from_previous_run(fake_redis):
    enqueue(fake_redis, ALERT, 60)
    fake_redis.xgroup_create("alerts", "copilot", id="0")
    assert fake_redis.xreadgroup("copilot", "worker-1", {"alerts": ">"}, count=1)  # delivered, never acked
    stop = threading.Event()
    graph = G(invoke=Mock(side_effect=lambda *a, **k: stop.set() or (_ for _ in ()).throw(RuntimeError("x"))))
    run_worker(fake_redis, graph, lambda _: None, stop)
    assert graph.invoke.call_count == 1
    assert fake_redis.xpending("alerts", "copilot")["pending"] == 0


def test_worker_resumes_expired_approvals_as_timeout(fake_redis):
    from copilot.approvals import register
    register(fake_redis, "old", 1)  # deadline long past
    register(fake_redis, "fresh", 2e10)
    stop, seen = threading.Event(), []
    def resume_fn(iid):
        seen.append(iid)
        stop.set()
        raise RuntimeError("one bad resume must not kill the loop")
    run_worker(fake_redis, Mock(), lambda _: None, stop, resume_fn=resume_fn)
    assert seen == ["old"] and fake_redis.zrange("approvals", 0, -1) == [b"fresh"]


def test_sweep_isolates_failing_id(fake_redis):
    from copilot.approvals import register
    register(fake_redis, "a", 1)
    register(fake_redis, "b", 2)
    stop, seen = threading.Event(), []
    def resume_fn(iid):
        seen.append(iid)
        if iid == "b":
            stop.set()
        if iid == "a":
            raise RuntimeError("x")
    run_worker(fake_redis, Mock(), lambda _: None, stop, resume_fn=resume_fn)
    assert seen == ["a", "b"]


def test_worker_passes_stream_entry_id(fake_redis, monkeypatch):
    enqueue(fake_redis, ALERT, 60)
    stop, seen = threading.Event(), []
    monkeypatch.setattr("copilot.worker.process_entry", lambda *a, **k: seen.append(k.get("entry_id")) or stop.set())
    run_worker(fake_redis, Mock(), lambda _: None, stop)
    assert seen == [fake_redis.xrange("alerts")[0][0]]
