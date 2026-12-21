"""Inject one fault into Deployment orders (namespace demo), or revert it.

Usage: python chaos/inject.py {bad_image,bad_deploy_crash,bad_probe} [--revert]
Stdlib only; everything goes through kubectl (override with KUBECTL, e.g. "k3s kubectl").
"""
import argparse
import json
import os
import shlex
import subprocess

KUBECTL = shlex.split(os.environ.get("KUBECTL", "kubectl"))
TARGET = ["deploy/orders", "-n", "demo"]
CONTAINER = "orders"  # container name in charts/demo


def kubectl(*args: str) -> str:
    return subprocess.run([*KUBECTL, *args], check=True, stdout=subprocess.PIPE, text=True).stdout


def bad_image() -> None:
    image = kubectl("get", *TARGET, "-o", "jsonpath={.spec.template.spec.containers[0].image}")
    repo = image.rsplit(":", 1)[0] if ":" in image.rsplit("/", 1)[-1] else image
    kubectl("set", "image", *TARGET, f"{CONTAINER}={repo}:does-not-exist")


def bad_deploy_crash() -> None:
    kubectl("set", "env", *TARGET, "CRASH_ON_START=1")


def bad_probe() -> None:
    patch = [{"op": "replace", "path": "/spec/template/spec/containers/0/readinessProbe/httpGet/path",
              "value": "/nope"}]
    kubectl("patch", *TARGET, "--type=json", "-p", json.dumps(patch))


FAULTS = {f.__name__: f for f in (bad_image, bad_deploy_crash, bad_probe)}

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("fault", choices=FAULTS)
    p.add_argument("--revert", action="store_true", help="kubectl rollout undo deploy/orders -n demo")
    a = p.parse_args()
    if a.revert:
        kubectl("rollout", "undo", *TARGET)
    else:
        FAULTS[a.fault]()
    print(f"{'reverted' if a.revert else 'injected'} {a.fault} on deploy/orders -n demo")
