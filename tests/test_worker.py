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
