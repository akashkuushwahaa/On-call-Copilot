"""Harvest real alerts for triage training: inject each fault into the k3d demo and save what Alertmanager fires.
Usage: python -m eval.harvest --rounds 7 [--faults a,b]. Resumable: existing round files are skipped.
The copilot is scaled to 0 meanwhile, so nothing here execs into it (hence not eval.live.reset)."""
import argparse
import json
import subprocess
import sys
from pathlib import Path

from copilot.models import Alert
from eval.catalog import FAULTS, Fault
from eval.live import INJECT, KUBECTL, ROOT, Clock, Kube, _wait

AM_PATH = ("/api/v1/namespaces/monitoring/services/http:kube-prometheus-stack-alertmanager:9093"
           "/proxy/api/v2/alerts?active=true")


def _demo_alerts(kube) -> list[dict]:
    alerts = json.loads(kube.run([*KUBECTL, "get", "--raw", AM_PATH]))
    return [a for a in alerts if a["labels"].get("namespace") == "demo"]


def reset(kube, clock) -> None:
    kube.run([*INJECT, "--reset"])

    def quiet():
        if _demo_alerts(kube):
            return False
        deps = json.loads(kube.run([*KUBECTL, "-n", "demo", "get", "deploy", "-o", "json"]))["items"]
        return all(d["spec"].get("replicas") == 1 and d["status"].get("readyReplicas") == 1 for d in deps)

    if not _wait(clock, 600, quiet):
        raise RuntimeError("demo not quiet and healthy after reset")
    clock.sleep(75)  # let Alertmanager flush "resolved" (group_interval), else the re-fire is suppressed


def _to_alert(a: dict) -> dict:
    labels = a["labels"]
    return Alert(fingerprint=a["fingerprint"], alertname=labels["alertname"], namespace=labels["namespace"],
                 pod=labels.get("pod"), labels=labels, annotations=a["annotations"], starts_at=a["startsAt"]).model_dump()


def harvest_one(kube, clock, fault: Fault, round_: int, out_dir: Path) -> Path | None:
    path = out_dir / f"{fault.name}-h{round_}.json"
    if path.exists():
        print(f"skip {path.stem}")
        return path
    reset(kube, clock)
    try:
        kube.run([*INJECT, fault.name])

        def expected():
            return [a for a in _demo_alerts(kube) if a["labels"].get("alertname") == fault.alert and a["status"]["state"] == "active"]

        if not (first := _wait(clock, 600, expected)):
            print(f"{path.stem}: {fault.alert} did not fire within 600s", file=sys.stderr)
            return None
        clock.sleep(30)  # catch sibling pods
        found = {a["fingerprint"]: a for a in [*first, *expected()]}
        out_dir.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")  # a killed run must not leave a truncated file that resume treats as done
        tmp.write_text(json.dumps({"fault": fault.name, "round": round_, "alerts": [_to_alert(a) for a in found.values()]},
                                  indent=2), encoding="utf-8")
        tmp.replace(path)
        print(f"{path.stem}: {len(found)} alert(s)")
        return path
    finally:
        try:
            kube.run([*INJECT, fault.name, "--revert"])
        except subprocess.CalledProcessError as e:  # must not mask the original error; the next reset checks health
            print(f"revert {fault.name} failed (exit {e.returncode})", file=sys.stderr)


def main(argv=None, kube=None, clock=Clock, out_dir=ROOT / "finetune" / "data" / "real") -> int:
    kube = kube or Kube()
    p = argparse.ArgumentParser()
    p.add_argument("--rounds", type=int, default=7)
    p.add_argument("--faults", default=",".join(FAULTS))
    a = p.parse_args(argv)
    faults = [FAULTS[n] for n in a.faults.split(",")]

    def scale(replicas: int):
        kube.run([*KUBECTL, "-n", "copilot", "scale", "deploy/oncall-copilot", f"--replicas={replicas}"])

    missed = 0
    try:
        scale(0)
        for round_ in range(1, a.rounds + 1):
            for fault in faults:
                missed += harvest_one(kube, clock, fault, round_, out_dir) is None
    finally:
        try:
            reset(kube, clock)  # nothing firing, so no queued webhook burst hits the copilot
        finally:
            scale(1)
    if missed:
        print(f"{missed} round file(s) missing; re-run to resume", file=sys.stderr)
    return 1 if missed else 0


if __name__ == "__main__":
    sys.exit(main())
