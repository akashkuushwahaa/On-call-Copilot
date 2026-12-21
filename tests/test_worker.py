import threading
from unittest.mock import Mock

from copilot.intake import enqueue
from copilot.models import Alert
from copilot.worker import run_worker

ALERT = Alert(fingerprint="f", alertname="A", namespace="n", pod="p", labels={}, annotations={}, starts_at="t")


def test_worker_processes_and_acks(fake_redis):
    enqueue(fake_redis, ALERT, 60)
    stop = threading.Event()
    def invoke(*a, **k):
        stop.set()
        raise RuntimeError("x")  # failure path must still ack
    graph = Mock(invoke=Mock(side_effect=invoke))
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
    graph = Mock(invoke=Mock(side_effect=invoke))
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
    graph = Mock(invoke=Mock(side_effect=lambda *a, **k: stop.set() or (_ for _ in ()).throw(RuntimeError("x"))))
    run_worker(fake_redis, graph, lambda _: None, stop)
    assert graph.invoke.call_count == 1
    assert fake_redis.xpending("alerts", "copilot")["pending"] == 0
