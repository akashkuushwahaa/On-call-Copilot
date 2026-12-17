import re

from copilot.models import Diagnosis, Evidence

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

_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def normalize(s: str) -> str:
    return " ".join(_ANSI.sub("", s).split())


def verify(d: Diagnosis, ev: Evidence) -> tuple[Diagnosis, bool]:
    haystack = normalize(ev.as_text())
    kept = [q for q in d.quotes if len(nq := normalize(q)) >= 8 and nq in haystack]
    ok = bool(kept)
    allowed = ok and d.target is not None and d.action in ALLOWED_ACTIONS[d.category]
    return d.model_copy(update={"quotes": kept, "action": d.action if allowed else "none"}), ok
