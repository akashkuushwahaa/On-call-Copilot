import re

from copilot.models import Alert, Diagnosis, Evidence

ALLOWED_ACTIONS: dict[str, frozenset[str]] = {
    "oom": frozenset({"restart"}),
    "resource_exhaustion": frozenset({"restart"}),
    "bad_deploy_crash": frozenset({"rollback"}),
    "bad_image": frozenset({"rollback"}),
    "bad_deploy_errors": frozenset({"rollback"}),
    "bad_probe": frozenset({"rollback"}),
    "dependency_down": frozenset({"scale_up"}),
    "cpu_saturation": frozenset({"scale_up"}),
    "slow_dependency": frozenset(),
    "disk_pressure": frozenset(),
    "unknown": frozenset(),
}

EVENTS_UNAVAILABLE = "(events unavailable)"  # gather()'s placeholder, proof of nothing

_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_SOURCE_TAG = re.compile(r"^\s*\[[^\]\n]{1,200}\]\s*")  # the "[<source>] " prefix evidence is shown with


def normalize(s: str) -> str:
    return " ".join(_ANSI.sub("", s).split())


def quote_hits(q: str, texts: list[str]) -> bool:
    """Is q (minus one copied source tag) at least 8 chars and found within a single text?"""
    nq = normalize(_SOURCE_TAG.sub("", q, count=1))
    return len(nq) >= 8 and any(nq in normalize(t) for t in texts)


def allowed_targets(alert: Alert, ev: Evidence, action: str) -> set[str]:
    if action == "restart":
        return {alert.pod} if alert.pod else set()
    if action == "rollback":
        return {i.source.removeprefix("rollouts/") for i in ev.items if i.source.startswith("rollouts/")}
    if action == "scale_up":
        mine = {i.source.removeprefix("rollouts/") for i in ev.items if i.source.startswith("rollouts/")}
        if alert.pod and alert.pod.count("-") >= 2:  # <deployment>-<rs-hash>-<suffix>, as in evidence.py
            mine.add(alert.pod.rsplit("-", 2)[0])
        for i in ev.items:
            if i.source == f"deployments/{alert.namespace}":
                for line in i.text.splitlines():
                    m = re.fullmatch(r"(\S+) ready=(\d+)/(\d+)", line.strip())
                    if m and (int(m[2]) < int(m[3]) or m[3] == "0"):
                        mine.add(m[1])
        return mine
    return set()


def verify(d: Diagnosis, ev: Evidence, alert: Alert) -> tuple[Diagnosis, bool]:
    items = [i for i in ev.items if i.text != EVENTS_UNAVAILABLE]
    texts = [i.text for i in items]
    kept = [q for q in d.quotes if quote_hits(q, texts)]
    ok = bool(kept)
    allowed = (ok and d.action in ALLOWED_ACTIONS[d.category]
               and d.target in allowed_targets(alert, ev, d.action))
    if d.action == "rollback":  # R16: the alert's own text is not proof enough to undo a deploy
        cluster = [i.text for i in items if not i.source.startswith("alert/")]
        allowed = allowed and any(quote_hits(q, cluster) for q in kept)
    return d.model_copy(update={"quotes": kept, "action": d.action if allowed else "none"}), ok
