from datetime import UTC, datetime
from unittest.mock import MagicMock

from kubernetes.client.exceptions import ApiException

from copilot.evidence import gather
from copilot.models import Alert, Diagnosis
from copilot.verify import verify

POD = "orders-7d9-x"


def _alert(pod=POD):
    return Alert(fingerprint="f", alertname="A", namespace="demo", pod=pod,
                 labels={}, annotations={}, starts_at="t")


def _rs(name, rev, image, day):
    rs = MagicMock()
    rs.metadata.name = name
    rs.metadata.annotations = {"deployment.kubernetes.io/revision": str(rev)}
    rs.metadata.creation_timestamp = datetime(2026, 1, day, tzinfo=UTC)
    rs.metadata.owner_references = [MagicMock(kind="Deployment")]
    rs.metadata.owner_references[0].name = "orders"
    rs.spec.template.spec.containers = [MagicMock(image=image)]
    return rs


def _clients(logs="line1\nline2", previous=None, pod_gone=False):
    core, apps = MagicMock(), MagicMock()
    if pod_gone:
        core.read_namespaced_pod.side_effect = ApiException(status=404)
    else:
        pod = MagicMock()
        pod.status.phase = "Running"
        cs = MagicMock(restart_count=3)
        cs.name = "app"
        cs.state.waiting.reason = "CrashLoopBackOff"
        cs.state.terminated = None
        pod.status.container_statuses = [cs]
        ref = MagicMock(kind="ReplicaSet")
        ref.name = "orders-7d9"
        pod.metadata.owner_references = [ref]
        core.read_namespaced_pod.return_value = pod
        parent = MagicMock()
        dref = MagicMock(kind="Deployment")
        dref.name = "orders"
        parent.metadata.owner_references = [dref]
        apps.read_namespaced_replica_set.return_value = parent
    ev = MagicMock()
    ev.last_timestamp = datetime(2026, 1, 1, tzinfo=UTC)
    ev.event_time = None
    ev.metadata.creation_timestamp = ev.last_timestamp
    ev.reason, ev.message = "BackOff", "Back-off restarting"
    core.list_namespaced_event.return_value.items = [ev]

    def log(name, namespace, tail_lines, previous=False):
        if previous:
            if isinstance(prev, Exception):
                raise prev
            return prev
        return logs
    prev = previous if previous is not None else "old1"
    core.read_namespaced_pod_log.side_effect = log
    dep = MagicMock()
    dep.metadata.name = "inventory"
    dep.spec.replicas = 0
    dep.status.ready_replicas = None
    apps.list_namespaced_deployment.return_value.items = [dep]
    apps.list_namespaced_replica_set.return_value.items = [
        _rs("orders-a", 1, "img:1", 1), _rs("orders-b", 2, "img:2", 2)]
    return core, apps


def test_items_in_order_with_rollout_history_newest_first():
    core, apps = _clients()
    ev = gather(_alert(), core, apps, 10000)
    assert [i.source for i in ev.items] == [
        f"pod/{POD}", "events/demo", f"logs/{POD}", f"logs-previous/{POD}", "rollouts/orders", "deployments/demo"]
    assert ev.items[-2].text.startswith("rev 2")
    assert "CrashLoopBackOff" in ev.items[0].text


def test_pod_gone_still_returns_events_and_rollouts():
    core, apps = _clients(pod_gone=True)
    ev = gather(_alert(), core, apps, 10000)
    srcs = [i.source for i in ev.items]
    assert "events/demo" in srcs and "rollouts/orders" in srcs
    assert not any(s.startswith("pod/") for s in srcs)
    core.list_namespaced_event.assert_called_with("demo", field_selector="involvedObject.name=orders")


def test_previous_logs_400_is_skipped():
    core, apps = _clients(previous=ApiException(status=400))
    ev = gather(_alert(), core, apps, 10000)
    assert not any(i.source.startswith("logs-previous/") for i in ev.items)


def test_budget_trims_old_log_lines():
    logs = "\n".join(f"log line {n}" for n in range(10000))
    core, apps = _clients(logs=logs)
    ev = gather(_alert(), core, apps, 2000)
    assert len(ev.as_text()) <= 2000
    assert "log line 9999" in ev.as_text()


def test_gather_only_reads_from_cluster():
    core, apps = _clients()
    gather(_alert(), core, apps, 10000)
    names = [c[0] for m in (core, apps) for c in m.method_calls]
    assert names and all(n.startswith(("read_", "list_")) for n in names)


def test_gather_lists_deployments():
    core, apps = _clients()
    ev = gather(_alert(), core, apps, 10000)
    item = next(i for i in ev.items if i.source == "deployments/demo")
    assert "inventory ready=0/0" in item.text


def test_alert_annotations_are_first_evidence_and_quotable():
    core, apps = _clients()
    alert = _alert().model_copy(update={"annotations": {
        "summary": "Pod demo/orders-x is CPU throttled", "description": "Throttled period ratio is 0.43"}})
    ev = gather(alert, core, apps, 10000)
    assert ev.items[0].source == "alert/A"
    assert ev.items[0].text == "Pod demo/orders-x is CPU throttled\nThrottled period ratio is 0.43"
    dg = Diagnosis(category="cpu_saturation", root_cause="x", quotes=["Throttled period ratio is 0.43"],
                   action="none", target=None)
    assert verify(dg, ev, alert)[1]
