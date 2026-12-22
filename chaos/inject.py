"""Inject one fault into the demo app (namespace demo), revert it, or reset the baseline.

Usage: python chaos/inject.py <fault> [--revert] | --reset | --chaos-tick --interval-min N --revert-after-min M
Config faults (on deploy/orders) record the post-inject revision in an annotation; revert runs
`rollout undo` only if the revision is still that one. Runtime faults revert by deleting the pods.
Stdlib only; everything goes through kubectl (override with KUBECTL, e.g. "k3s kubectl").
"""
import argparse
import json
import os
import random
import shlex
import subprocess
import time

KUBECTL = shlex.split(os.environ.get("KUBECTL", "kubectl"))
NS = ["-n", "demo"]
ORDERS = ["deploy/orders", *NS]
CONTAINER = "orders"  # container name in charts/demo
ANN = "chaos.oncall/injected-revision"
REV = r"{.metadata.annotations.deployment\.kubernetes\.io/revision}"
APPS = ("frontend", "orders", "inventory")


def _run(argv: list[str]) -> str:
    return subprocess.run(argv, check=True, stdout=subprocess.PIPE, text=True).stdout


RUN = _run  # tests replace these two
SLEEP = time.sleep
NOW = time.time  # tests replace these two as well
CHOOSE = random.choice
STATE = "configmap", "chaos-state"


def kubectl(*args: str) -> str:
    return RUN([*KUBECTL, *args])


def revision() -> str:
    return kubectl("get", *ORDERS, "-o", f"jsonpath={REV}").strip()


def bad_image() -> None:
    image = kubectl("get", *ORDERS, "-o", "jsonpath={.spec.template.spec.containers[0].image}")
    repo = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    kubectl("set", "image", *ORDERS, f"{CONTAINER}={repo}:does-not-exist")


def bad_deploy_crash() -> None:
    kubectl("set", "env", *ORDERS, "CRASH_ON_START=1")


def bad_deploy_errors() -> None:
    kubectl("set", "env", *ORDERS, "FAIL_ROUTE=1")


def bad_probe() -> None:
    patch = [{"op": "replace", "path": "/spec/template/spec/containers/0/readinessProbe/httpGet/path",
              "value": "/nope"}]
    kubectl("patch", *ORDERS, "--type=json", "-p", json.dumps(patch))


def dependency_down() -> None:
    kubectl("scale", "deploy/inventory", *NS, "--replicas=0")


def _runtime(app: str, path: str):
    def fault() -> None:
        pod = kubectl("get", "pod", "-l", f"app={app}", *NS, "--field-selector=status.phase=Running",
                      "-o", "jsonpath={.items[0].metadata.name}").strip()
        code = ("import urllib.request as u\ntry: u.urlopen(u.Request('http://localhost:8000"
                f"{path}', method='POST'), timeout=30)\nexcept Exception: pass")  # the pod may die mid-request
        kubectl("exec", pod, *NS, "--", "python", "-c", code)
    fault.__name__ = path.rsplit("/", 1)[-1]
    return fault


# name -> (apply fn, kind, app); kind "config" reverts via rollout undo, "runtime" via pod delete
FAULTS = {
    "oom": (_runtime("orders", "/fault/leak"), "runtime", "orders"),
    "bad_deploy_crash": (bad_deploy_crash, "config", "orders"),
    "bad_image": (bad_image, "config", "orders"),
    "bad_deploy_errors": (bad_deploy_errors, "config", "orders"),
    "bad_probe": (bad_probe, "config", "orders"),
    "dependency_down": (dependency_down, "scale", "inventory"),
    "cpu_saturation": (_runtime("orders", "/fault/cpu"), "runtime", "orders"),
    "resource_exhaustion": (_runtime("inventory", "/fault/conn-leak"), "runtime", "inventory"),
    "slow_dependency": (_runtime("inventory", "/fault/slow"), "runtime", "inventory"),
    "disk_pressure": (_runtime("orders", "/fault/disk"), "runtime", "orders"),
}


def inject(name: str) -> None:
    fn, kind, _ = FAULTS[name]
    before = revision() if kind == "config" else ""
    fn()
    if kind == "config":
        rev = revision()
        for _ in range(10):  # the deployment controller bumps the revision asynchronously
            if rev != before:
                break
            SLEEP(1)
            rev = revision()
        kubectl("annotate", *ORDERS, "--overwrite", f"{ANN}={rev}")


def revert(name: str) -> None:
    _, kind, app = FAULTS[name]
    if kind == "config":
        injected = kubectl("get", *ORDERS, "-o", "jsonpath={.metadata.annotations.chaos\\.oncall/injected-revision}").strip()
        if injected and injected == revision():
            kubectl("rollout", "undo", *ORDERS)
        kubectl("annotate", *ORDERS, f"{ANN}-")
    elif kind == "scale":
        kubectl("scale", f"deploy/{app}", *NS, "--replicas=1")
    else:
        kubectl("delete", "pod", "-l", f"app={app}", *NS)


def reset() -> None:
    for app in APPS:
        kubectl("scale", f"deploy/{app}", *NS, "--replicas=1")
    for phase in ("Failed", "Succeeded"):  # evicted pods end in either phase
        kubectl("delete", "pod", *NS, f"--field-selector=status.phase={phase}")
    for app in APPS:
        kubectl("rollout", "status", f"deploy/{app}", *NS, "--timeout=3m")


def chaos_tick(interval_min: int, revert_after_min: int) -> str:
    """One CronJob run: revert an old fault, else inject a random one when the interval has passed."""
    out = kubectl("get", *STATE, *NS, "--ignore-not-found", "-o", "json")
    if not out.strip():
        kubectl("create", *STATE, *NS)
    data = (json.loads(out).get("data") or {}) if out.strip() else {}
    now = int(NOW())

    def save(**kv: str) -> None:
        kubectl("patch", *STATE, *NS, "-p", json.dumps({"data": {k: str(v) for k, v in kv.items()}}))

    if data.get("fault"):
        if now - int(data.get("injected_at") or 0) < revert_after_min * 60:
            return f"skip: {data['fault']} active"
        revert(data["fault"])
        reset()
        save(fault="")
        return f"reverted {data['fault']}"
    if now - int(data.get("last_injected_at") or 0) < interval_min * 60:
        return "skip: interval not reached"
    name = CHOOSE(list(FAULTS))
    save(fault=name, injected_at=now, last_injected_at=now)  # write-ahead: a half-applied fault still gets reverted
    inject(name)
    return f"injected {name}"


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("fault", nargs="?", choices=FAULTS)
    p.add_argument("--revert", action="store_true", help="undo the fault (see module doc)")
    p.add_argument("--reset", action="store_true", help="restore the baseline (1 replica each, no Failed/Succeeded pods)")
    p.add_argument("--chaos-tick", action="store_true", help="CronJob mode: one fault at a time, self-reverting")
    p.add_argument("--interval-min", type=int, default=180)
    p.add_argument("--revert-after-min", type=int, default=45)
    a = p.parse_args()
    if a.chaos_tick:
        print(chaos_tick(a.interval_min, a.revert_after_min))
    elif a.reset:
        reset()
        print("reset demo baseline")
    elif not a.fault:
        p.error("fault required unless --reset")
    elif a.revert:
        revert(a.fault)
        print(f"reverted {a.fault}")
    else:
        inject(a.fault)
        print(f"injected {a.fault}")
