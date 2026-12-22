"""Read-only evidence gathering. Only read_* / list_* client calls."""
from kubernetes.client import AppsV1Api, CoreV1Api
from kubernetes.client.exceptions import ApiException

from copilot.models import Alert, Evidence, EvidenceItem

REVISION = "deployment.kubernetes.io/revision"


def _owner(obj, kind):
    for ref in obj.metadata.owner_references or []:
        if ref.kind == kind:
            return ref.name
    return None


def _pod_summary(pod) -> str:
    lines = [f"phase={pod.status.phase}"]
    for cs in pod.status.container_statuses or []:
        st = cs.state
        detail = ""
        if st and st.waiting:
            detail = f" waiting={st.waiting.reason}"
        elif st and st.terminated:
            detail = f" terminated={st.terminated.reason} exit={st.terminated.exit_code}"
        last = getattr(cs, "last_state", None)
        if last and last.terminated:
            detail += f" last_terminated={last.terminated.reason}"
        lines.append(f"container={cs.name} restarts={cs.restart_count}{detail}")
    return "\n".join(lines)


def _event_time(e):
    return e.last_timestamp or e.event_time or e.metadata.creation_timestamp


def _events(core, namespace, name) -> str:
    items = core.list_namespaced_event(namespace, field_selector=f"involvedObject.name={name}").items
    items = sorted(items, key=_event_time)[-20:]
    return "\n".join(f"{_event_time(e)} {e.reason}: {e.message}" for e in items)


def _rollouts(apps, namespace, deployment) -> str:
    rss = [r for r in apps.list_namespaced_replica_set(namespace).items
           if _owner(r, "Deployment") == deployment]
    rss.sort(key=lambda r: int((r.metadata.annotations or {}).get(REVISION, 0)), reverse=True)
    return "\n".join(
        f"rev {(r.metadata.annotations or {}).get(REVISION)} "
        f"image={r.spec.template.spec.containers[0].image} created={r.metadata.creation_timestamp}"
        for r in rss)


def _trim(ev: Evidence, budget: int) -> None:
    over = len(ev.as_text()) - budget
    for prefix in ("logs-previous/", "logs/"):
        for item in ev.items:
            if over <= 0:
                return
            if not item.source.startswith(prefix):
                continue
            lines = item.text.split("\n")
            while lines and over > 0:
                over -= len(lines.pop(0)) + 1
            item.text = "\n".join(lines)


def gather(alert: Alert, core: CoreV1Api, apps: AppsV1Api, budget_chars: int) -> Evidence:
    ns, pod_name = alert.namespace, alert.pod
    items: list[EvidenceItem] = []
    if text := "\n".join(v for k in ("summary", "description") if (v := alert.annotations.get(k))):
        items.append(EvidenceItem(source=f"alert/{alert.alertname}", text=text))
    deployment = alert.labels.get("deployment")
    pod = None
    if pod_name:
        try:
            pod = core.read_namespaced_pod(pod_name, ns)
        except ApiException:
            pass
    if pod is not None:
        rs_name = _owner(pod, "ReplicaSet")
        if rs_name:
            try:
                deployment = _owner(apps.read_namespaced_replica_set(rs_name, ns), "Deployment") or deployment
            except ApiException:
                pass
        items.append(EvidenceItem(source=f"pod/{pod_name}", text=_pod_summary(pod)))
    if not deployment and pod_name and pod_name.count("-") >= 2:
        deployment = pod_name.rsplit("-", 2)[0]

    subject = pod_name if pod is not None else deployment or pod_name
    if subject:
        items.append(EvidenceItem(source=f"events/{ns}", text=_events(core, ns, subject)))
    if pod is not None:
        for prefix, kw in (("logs", {}), ("logs-previous", {"previous": True})):
            try:
                text = core.read_namespaced_pod_log(pod_name, ns, tail_lines=50, **kw)
            except ApiException:
                continue
            items.append(EvidenceItem(source=f"{prefix}/{pod_name}", text=text.rstrip("\n")))
    if deployment:
        try:
            items.append(EvidenceItem(source=f"rollouts/{deployment}", text=_rollouts(apps, ns, deployment)))
        except ApiException:
            pass

    try:
        deps = apps.list_namespaced_deployment(ns).items
        items.append(EvidenceItem(source=f"deployments/{ns}", text="\n".join(
            f"{x.metadata.name} ready={x.status.ready_replicas or 0}/{x.spec.replicas}" for x in deps)))
    except ApiException:
        pass

    ev = Evidence(items=items)
    _trim(ev, budget_chars)
    return ev
