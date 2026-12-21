"""The only module allowed to write to the cluster. Every action is guarded."""
import time
from datetime import datetime

import httpx
from kubernetes.client import ApiClient

from copilot.evidence import REVISION, _owner
from copilot.models import Alert, Diagnosis


HASH = "pod-template-hash"
ROLLED_BACK_FROM = "oncall-copilot/rolled-back-from"  # Deployment annotation: hash of the revision we left


class ActionRefused(Exception):
    """The message is the reason a human reads."""


def _rev(rs) -> int:
    return int((rs.metadata.annotations or {}).get(REVISION, 0))


def _rollback(apps, ns, dep, s, now):
    rss = sorted((x for x in apps.list_namespaced_replica_set(ns).items if _owner(x, "Deployment") == dep),
                 key=_rev, reverse=True)
    if len(rss) < 2:
        raise ActionRefused(f"{dep} has no previous revision to roll back to")
    # a rollout that re-adopts an old ReplicaSet (undo, repeated deploy) has an old creation time;
    # the Deployment's Progressing condition is bumped on every rollout
    d = apps.read_namespaced_deployment(dep, ns)
    stamps = [rss[0].metadata.creation_timestamp] + [
        c.last_update_time for c in d.status.conditions or []
        if c.type == "Progressing" and c.last_update_time]
    if (now - max(stamps)).total_seconds() > s.rollback_window_s:
        raise ActionRefused(f"no rollout of {dep} in the last {s.rollback_window_s // 60} min")
    prev = rss[1]
    # never roll back onto the bad revision we last rolled back from (2nd approval, stale click after a human undo)
    if prev.spec.template.metadata.labels.get(HASH) == (d.metadata.annotations or {}).get(ROLLED_BACK_FROM):
        raise ActionRefused("would re-apply the revision the copilot rolled back from")
    template = ApiClient().sanitize_for_serialization(prev.spec.template)
    template["metadata"]["labels"].pop(HASH, None)
    ops = [{"op": "replace", "path": "/spec/template", "value": template},
           {"op": "add", "path": "/metadata/annotations/" + ROLLED_BACK_FROM.replace("/", "~1"),
            "value": rss[0].spec.template.metadata.labels.get(HASH, "")}]
    return lambda: (
        apps.patch_namespaced_deployment(dep, ns, ops),
        f"rolled back {dep} to rev {_rev(prev)} (image={prev.spec.template.spec.containers[0].image})")[1]


def _restart(core, ns, pod):
    owners = core.read_namespaced_pod(pod, ns).metadata.owner_references or []
    if not any(o.kind in ("ReplicaSet", "StatefulSet") for o in owners):
        raise ActionRefused(f"pod {pod} is not owned by a ReplicaSet/StatefulSet, deleting it would not bring it back")
    return lambda: (core.delete_namespaced_pod(pod, ns), f"deleted pod {pod}")[1]


def _scale_up(apps, ns, dep, s):
    n = apps.read_namespaced_deployment(dep, ns).spec.replicas or 0
    if n >= s.max_replicas:
        raise ActionRefused(f"{dep} already at {n} replicas (max {s.max_replicas})")
    return lambda: (apps.patch_namespaced_deployment(dep, ns, {"spec": {"replicas": n + 1}}),
                    f"scaled {dep} {n}→{n + 1}")[1]


def execute(alert: Alert, d: Diagnosis, apps, core, r, s, now: datetime) -> str:
    ns = alert.namespace
    if ns not in s.write_namespaces:
        raise ActionRefused(f"namespace {ns} is not in WRITE_NAMESPACES")
    if d.action == "none" or not d.target:
        raise ActionRefused("no action or target to execute")
    # checks use read calls only and return the write as a thunk
    if d.action == "rollback":
        write = _rollback(apps, ns, d.target, s, now)
    elif d.action == "restart":
        write = _restart(core, ns, d.target)
    elif d.action == "scale_up":
        write = _scale_up(apps, ns, d.target, s)
    else:
        raise ActionRefused(f"unsupported action {d.action}")
    key = f"action_lock:{ns}/{d.target}"
    if not r.set(key, 1, nx=True, ex=s.action_cooldown_s):
        raise ActionRefused(f"cooldown: {ns}/{d.target} was acted on in the last {s.action_cooldown_s // 60} min")
    try:
        return write()
    except Exception:
        r.delete(key)  # nothing changed, don't hold the cooldown
        raise


def wait_resolved(am_url: str, fingerprint: str, timeout_s: int, interval_s: int = 30,
                  sleep=time.sleep, get=httpx.get) -> bool:
    if not am_url:
        return False
    waited = 0
    while True:
        try:
            resp = get(f"{am_url}/api/v2/alerts?active=true", timeout=10)
            resp.raise_for_status()
            alerts = resp.json()
            firing = not isinstance(alerts, list) or any(
                isinstance(a, dict) and a.get("fingerprint") == fingerprint for a in alerts)
        except (httpx.HTTPError, ValueError):  # request error counts as still firing
            firing = True
        if not firing:
            return True
        if waited >= timeout_s:
            return False
        sleep(interval_s)
        waited += interval_s
