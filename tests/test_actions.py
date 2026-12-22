import ast
import pathlib
import re
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock

import fakeredis
import httpx
import pytest
from kubernetes.client import (
    V1Container,
    V1Deployment,
    V1DeploymentSpec,
    V1ObjectMeta,
    V1OwnerReference,
    V1Pod,
    V1PodSpec,
    V1PodTemplateSpec,
    V1ReplicaSet,
    V1ReplicaSetSpec,
)

from copilot.actions import ActionRefused, execute, wait_resolved
from copilot.config import Settings
from copilot.evidence import REVISION
from copilot.models import Alert, Diagnosis

NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
S = Settings(redis_url="x", discord_token=None, discord_channel_id=None, llm_model="m", triage_model="m",
             watch_namespaces=(), evidence_budget_chars=1, dedupe_ttl_s=1, write_namespaces=("demo",))


def alert(ns="demo"):
    return Alert(fingerprint="f", alertname="A", namespace=ns, pod=None, labels={}, annotations={}, starts_at="")


def diag(action, target):
    return Diagnosis(category="unknown", root_cause="x", quotes=[], action=action, target=target)


def rs(name, rev, age_min, image):
    tpl = V1PodTemplateSpec(metadata=V1ObjectMeta(labels={"app": "orders", "pod-template-hash": f"h{rev}"}),
                            spec=V1PodSpec(containers=[V1Container(name="c", image=image)]))
    return V1ReplicaSet(
        metadata=V1ObjectMeta(name=name, annotations={REVISION: str(rev)},
                              creation_timestamp=NOW - timedelta(minutes=age_min),
                              owner_references=[V1OwnerReference(api_version="apps/v1", kind="Deployment",
                                                                 name="orders", uid="u")]),
        spec=V1ReplicaSetSpec(selector={}, template=tpl))


def mocks(*rss):
    apps, core = MagicMock(), MagicMock()
    apps.list_namespaced_replica_set.return_value.items = list(rss)
    return apps, core, fakeredis.FakeRedis()


def test_refuses_namespace_not_in_write_namespaces():
    apps, core, r = mocks()
    with pytest.raises(ActionRefused):
        execute(alert("prod"), diag("rollback", "orders"), apps, core, r, S, NOW)
    assert apps.method_calls == [] and core.method_calls == []


def test_rollback_patches_previous_template():
    apps, core, r = mocks(rs("o-3", 3, 10, "img3"), rs("o-2", 2, 100, "img2"))
    out = execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    apps.patch_namespaced_deployment.assert_called_once()
    name, ns, body = apps.patch_namespaced_deployment.call_args.args
    assert (name, ns) == ("orders", "demo")
    op, mark = body
    assert mark == {"op": "add", "path": "/metadata/annotations/oncall-copilot~1rolled-back-from", "value": "h3"}
    assert op["op"] == "replace" and op["path"] == "/spec/template"
    assert op["value"]["metadata"]["labels"] == {"app": "orders"}
    assert op["value"]["spec"]["containers"][0]["image"] == "img2"
    assert "rev 2" in out and "img2" in out


def test_rollback_refused_without_recent_rollout():
    apps, core, r = mocks(rs("o-3", 3, 120, "img3"), rs("o-2", 2, 200, "img2"))
    with pytest.raises(ActionRefused, match="no rollout of orders in the last 60 min"):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    apps.patch_namespaced_deployment.assert_not_called()


def test_rollback_allowed_when_rollout_reused_an_old_replicaset():
    apps, core, r = mocks(rs("o-3", 3, 9000, "img3"), rs("o-2", 2, 9100, "img2"))
    apps.read_namespaced_deployment.return_value.status.conditions = [cond("Progressing", 2)]
    assert "img2" in execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)


def cond(type_, age_min):
    return MagicMock(type=type_, last_update_time=NOW - timedelta(minutes=age_min))


def test_rollback_refused_when_progressing_is_older_than_window():
    apps, core, r = mocks(rs("o-3", 3, 9000, "img3"), rs("o-2", 2, 9100, "img2"))
    apps.read_namespaced_deployment.return_value.status.conditions = [cond("Progressing", 120)]
    with pytest.raises(ActionRefused, match="no rollout"):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    apps.patch_namespaced_deployment.assert_not_called()


def test_rollback_ignores_recent_non_progressing_condition():
    apps, core, r = mocks(rs("o-3", 3, 9000, "img3"), rs("o-2", 2, 9100, "img2"))
    apps.read_namespaced_deployment.return_value.status.conditions = [cond("Available", 1)]
    with pytest.raises(ActionRefused, match="no rollout"):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    apps.patch_namespaced_deployment.assert_not_called()


def test_rollback_refused_onto_revision_the_copilot_rolled_back_from():
    apps, core, r = mocks(rs("o-3", 3, 1, "img3"), rs("o-2", 2, 100, "img2"))
    apps.read_namespaced_deployment.return_value.metadata.annotations = {"oncall-copilot/rolled-back-from": "h2"}
    with pytest.raises(ActionRefused, match="rolled back from"):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    apps.patch_namespaced_deployment.assert_not_called()


def test_rollback_allowed_when_annotation_names_a_different_revision():
    apps, core, r = mocks(rs("o-3", 3, 1, "img3"), rs("o-2", 2, 100, "img2"))
    apps.read_namespaced_deployment.return_value.metadata.annotations = {"oncall-copilot/rolled-back-from": "h9"}
    assert "img2" in execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)


def test_rollback_refused_with_single_revision():
    apps, core, r = mocks(rs("o-3", 3, 10, "img3"))
    with pytest.raises(ActionRefused):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)


def test_restart_deletes_controlled_pod_only():
    apps, core, r = mocks()
    owned = V1Pod(metadata=V1ObjectMeta(name="orders-1", owner_references=[
        V1OwnerReference(api_version="apps/v1", kind="ReplicaSet", name="o-3", uid="u")]))
    core.read_namespaced_pod.return_value = owned
    assert execute(alert(), diag("restart", "orders-1"), apps, core, r, S, NOW) == "deleted pod orders-1"
    core.delete_namespaced_pod.assert_called_once_with("orders-1", "demo")
    core.read_namespaced_pod.return_value = V1Pod(metadata=V1ObjectMeta(name="bare"))
    with pytest.raises(ActionRefused):
        execute(alert(), diag("restart", "bare"), apps, core, r, S, NOW)


def test_scale_up_increments_and_caps():
    apps, core, r = mocks()
    apps.read_namespaced_deployment.return_value = V1Deployment(spec=V1DeploymentSpec(
        replicas=0, selector={}, template=V1PodTemplateSpec()))
    assert execute(alert(), diag("scale_up", "inventory"), apps, core, r, S, NOW) == "scaled inventory 0→1"
    apps.patch_namespaced_deployment.assert_called_once_with("inventory", "demo", {"spec": {"replicas": 1}})
    apps.read_namespaced_deployment.return_value.spec.replicas = 3
    with pytest.raises(ActionRefused):
        execute(alert(), diag("scale_up", "other"), apps, core, r, S, NOW)


def test_cooldown_blocks_second_action_on_same_target():
    apps, core, r = mocks(rs("o-3", 3, 10, "img3"), rs("o-2", 2, 100, "img2"))
    execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    assert r.ttl("action_lock:demo/orders") > 0
    with pytest.raises(ActionRefused, match="cooldown"):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    assert apps.patch_namespaced_deployment.call_count == 1


def test_wait_resolved():
    firing = [[{"fingerprint": "f"}], [{"fingerprint": "f"}], []]
    calls = []

    def get(url, **kw):
        calls.append(url)
        return MagicMock(json=lambda: firing[len(calls) - 1])

    assert wait_resolved("http://am", "f", 600, 1, sleep=lambda s: None, get=get) is True
    assert len(calls) == 3 and calls[0] == "http://am/api/v2/alerts?active=true"
    def boom(url, **kw):
        raise httpx.ConnectError("down")

    bad = lambda url, **kw: MagicMock(raise_for_status=MagicMock(side_effect=httpx.HTTPStatusError(
        "503", request=None, response=None)), json=list)
    dictbody = lambda url, **kw: MagicMock(json=lambda: {"x": 1})
    for g in (boom, bad, dictbody):
        assert wait_resolved("http://am", "f", 3, 1, sleep=lambda s: None, get=g) is False
    always = lambda url, **kw: MagicMock(json=lambda: [{"fingerprint": "f"}])
    assert wait_resolved("http://am", "f", 3, 1, sleep=lambda s: None, get=always) is False
    assert wait_resolved("", "f", 3, 1, get=pytest.fail) is False


WRITE = re.compile(r"^(create|patch|replace|delete)_(namespaced|cluster|collection|node|namespace|persistent_volume|custom_object)")


def _write_calls(path):
    return [n.func.attr for n in ast.walk(ast.parse(path.read_text(encoding='utf-8')))
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and WRITE.match(n.func.attr)]


def test_write_calls_only_in_actions_module():
    root = pathlib.Path(__file__).parent.parent
    assert _write_calls(root / "copilot" / "actions.py")  # the scan provably works
    for pkg in ("copilot", "eval"):
        if not (root / pkg).is_dir():
            continue
        for f in (root / pkg).rglob("*.py"):
            if f != root / "copilot" / "actions.py":
                assert _write_calls(f) == [], str(f)


def test_restart_refuses_job_or_daemonset_owner():
    apps, core, r = mocks()
    for kind in ("Job", "DaemonSet"):
        core.read_namespaced_pod.return_value = V1Pod(metadata=V1ObjectMeta(name="p", owner_references=[
            V1OwnerReference(api_version="v1", kind=kind, name="x", uid="u")]))
        with pytest.raises(ActionRefused):
            execute(alert(), diag("restart", "p"), apps, core, r, S, NOW)
    core.delete_namespaced_pod.assert_not_called()


def test_failed_write_releases_lock():
    apps, core, r = mocks(rs("o-3", 3, 10, "img3"), rs("o-2", 2, 100, "img2"))
    apps.patch_namespaced_deployment.side_effect = RuntimeError("403")
    with pytest.raises(RuntimeError):
        execute(alert(), diag("rollback", "orders"), apps, core, r, S, NOW)
    assert not r.exists("action_lock:demo/orders")


def test_action_none_refused_without_writes():
    apps, core, r = mocks()
    with pytest.raises(ActionRefused):
        execute(alert(), diag("none", "orders"), apps, core, r, S, NOW)
    assert apps.method_calls == [] and core.method_calls == []


def test_unsupported_action_refused_without_writes():
    apps, core, r = mocks()
    d = Diagnosis.model_construct(category="unknown", root_cause="x", quotes=[], action="bogus", target="orders")
    with pytest.raises(ActionRefused, match="unsupported"):
        execute(alert(), d, apps, core, r, S, NOW)
    assert apps.method_calls == [] and core.method_calls == []
