"""Live eval: inject each fault into the k3d demo, let the copilot diagnose, approve through the real
claim+resume CLI, record the outcome. Usage: python -m eval.live --runs 3 [--faults a,b] [--out DIR] [--recordings DIR]
Everything touching the cluster goes through Kube.run. Exit 3 = LLM quota hit, re-run later (resumable)."""
import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

from eval.catalog import FAULTS, Fault
from eval.metrics import render_report, score

ROOT = Path(__file__).resolve().parent.parent
KUBECTL = shlex.split(os.environ.get("KUBECTL", "kubectl"))
INJECT = [sys.executable, str(ROOT / "chaos" / "inject.py")]
RECHECK_TIMEOUT_S = 600
INCIDENT_TIMEOUT_S = 1200  # one LLM call can take 5 attempts x 60s plus backoff
TERMINAL = ("resolved", "still_firing", "action_failed", "rejected", "expired", "failed")
AM = ("import httpx,json;print(json.dumps(httpx.get("
      "'http://kube-prometheus-stack-alertmanager.monitoring:9093/api/v2/alerts?active=true').json()))")


class Kube:
    def run(self, argv: list[str]) -> str:
        return subprocess.run(argv, check=True, stdout=subprocess.PIPE, text=True, encoding="utf-8").stdout


class Clock:
    now = staticmethod(time.time)
    sleep = staticmethod(time.sleep)


class Quota(Exception):
    pass


def _redis(kube, *args) -> str:
    return kube.run([*KUBECTL, "exec", "-n", "copilot", "deploy/oncall-copilot-redis", "--", "redis-cli", *args]).replace("\r", "")


def _approve(kube, iid: str, verb: str) -> None:
    kube.run([*KUBECTL, "-n", "copilot", "exec", "deploy/oncall-copilot", "--", "python", "-m", "copilot.approve", iid, verb])


def _iso(t: float) -> str:
    return datetime.fromtimestamp(t, UTC).strftime("%Y-%m-%dT%H:%M:%S")


def pick_incident(incidents: list[dict], fault: Fault, since: str) -> tuple[dict | None, list[dict]]:
    new = [i for i in incidents if i["alert"].get("starts_at", "") > since]
    mine = [i for i in new if i["alert"].get("alertname") == fault.alert]
    best = min(mine, key=lambda i: (i["alert"]["starts_at"], i["id"]), default=None)  # earliest, deterministic
    return best, [i for i in new if i is not best]


def sweep(kube) -> None:
    """Reject every pending approval, whatever its age, so nothing approvable outlives the run."""
    for key in _redis(kube, "--scan", "--pattern", "incident:*").split():
        if _redis(kube, "HGET", key, "status").strip() == "awaiting_approval":
            try:
                _approve(kube, key.removeprefix("incident:"), "reject")
            except subprocess.CalledProcessError as e:
                print(f"reject {key} failed (exit {e.returncode})", file=sys.stderr)


def drain(kube, clock, timeout_s=300) -> None:
    """Wait for the copilot to work through its alert stream, then sweep what it raised late."""
    def idle():
        lines = _redis(kube, "XINFO", "GROUPS", "alerts").split("\n")
        group = dict(zip(lines[::2], lines[1::2]))  # one consumer group: field, value, field, value
        return group.get("pending") == "0" and group.get("lag") == "0"

    if not _wait(clock, timeout_s, idle):
        print(f"alerts stream not drained after {timeout_s}s; a late incident may still await approval", file=sys.stderr)
    sweep(kube)


def _wait(clock, timeout_s: float, poll, every: float = 10):
    """Call poll() until it returns something truthy or the timeout passes (then None)."""
    end = clock.now() + timeout_s
    while True:
        if r := poll():
            return r
        if clock.now() >= end:
            return None
        clock.sleep(every)


def reset(kube, timeout_s=600, clock=Clock, am_flush_s=75) -> None:
    sweep(kube)
    kube.run([*INJECT, "--reset"])
    for pat in ("dedupe:*", "action_lock:*"):
        if keys := _redis(kube, "--scan", "--pattern", pat).split():
            _redis(kube, "DEL", *keys)

    def quiet():
        alerts = json.loads(kube.run([*KUBECTL, "-n", "copilot", "exec", "deploy/oncall-copilot", "--", "python", "-c", AM]))
        if any(a.get("labels", {}).get("namespace") == "demo" for a in alerts):
            return False
        deps = json.loads(kube.run([*KUBECTL, "-n", "demo", "get", "deploy", "-o", "json"]))["items"]
        return all(d["spec"].get("replicas") == 1 and d["status"].get("readyReplicas") == 1 for d in deps)

    if not _wait(clock, timeout_s, quiet):
        raise RuntimeError("demo not quiet and healthy after reset")
    clock.sleep(am_flush_s)  # let Alertmanager flush "resolved" (group_interval), else the re-fire is suppressed


def _load(kube, key: str) -> dict:
    h = lambda f: _redis(kube, "HGET", key, f).rstrip("\n")
    inc = {"id": key.removeprefix("incident:"), "status": h("status"), "error": h("error"), "alert": json.loads(h("alert_json") or "{}")}
    for f in ("diagnosis", "triage", "evidence", "diagnosis_raw"):
        inc[f] = json.loads(raw) if (raw := h(f"{f}_json")) else None
    inc["diagnosed_at"] = float(d) if (d := h("diagnosed_at")) else None
    return inc


def incidents_since(kube, since: str) -> list[dict]:
    out = []
    for key in _redis(kube, "--scan", "--pattern", "incident:*").split():
        a = _redis(kube, "HGET", key, "alert_json").strip()
        if a and json.loads(a).get("starts_at", "") > since:
            out.append(_load(kube, key))
    return out


def cost_usd(iid: str) -> float | None:
    pk, sk, host = (os.environ.get(k) for k in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST"))
    if not (pk and sk and host):
        return None
    try:
        import httpx
        r = httpx.get(f"{host.rstrip('/')}/api/public/traces", params={"sessionId": iid}, auth=(pk, sk), timeout=20)
        r.raise_for_status()
        return sum(t.get("totalCost") or 0 for t in r.json()["data"])
    except Exception:  # noqa: BLE001
        return None


def run_one(kube, clock, fault: Fault, run: int, rec_dir: Path, cost=cost_usd) -> dict:
    reset(kube, clock=clock)
    injected_at = clock.now()
    since = _iso(injected_at - 30)  # tolerate laptop/cluster clock skew; reset guarantees quiet
    rec = {"fault": fault.name, "run": run, "injected_at": injected_at, "extras": []}
    try:
        kube.run([*INJECT, fault.name])
        chosen = []

        def first():
            if chosen:  # stick with the first pick across polls
                inc = _load(kube, f"incident:{chosen[0]}")
            else:
                inc, _ = pick_incident(incidents_since(kube, since), fault, since)
                if inc:
                    chosen.append(inc["id"])
            return inc if inc and inc["status"] in ("diagnosed", "awaiting_approval", "failed") else None

        inc = _wait(clock, INCIDENT_TIMEOUT_S, first)
        if inc is None:
            rec["status"] = "failed"
            rec["extras"].append(f"no incident for the expected alert within {INCIDENT_TIMEOUT_S}s")
            inc = {"id": None, "alert": None, "diagnosis": None, "error": ""}
        elif inc["status"] == "awaiting_approval":
            try:
                _approve(kube, inc["id"], "approve")
            except subprocess.CalledProcessError as e:
                rec["extras"].append(f"approve CLI exit {e.returncode}")
            done = _wait(clock, RECHECK_TIMEOUT_S + 120, lambda: (i := _load(kube, f"incident:{inc['id']}"))["status"] in TERMINAL and i)
            inc = done or _load(kube, f"incident:{inc['id']}")
        rec["status"] = inc.get("status") or rec.get("status")
        for o in incidents_since(kube, since):
            if o["id"] != inc["id"]:
                rec["extras"].append(f"other incident {o['alert'].get('alertname')}: {o['status']}/{(o['diagnosis'] or {}).get('category')}")
        rec.update({k: inc.get(k) for k in ("alert", "diagnosis", "triage", "evidence", "diagnosis_raw", "diagnosed_at", "error")})
        rec["incident_id"] = inc["id"]
        rec["outcome"] = rec["status"]
        rec["cost_usd"] = cost(inc["id"]) if inc["id"] else None
        rec_dir.mkdir(parents=True, exist_ok=True)
        if "429" in (inc.get("error") or ""):
            raise Quota(inc["error"])
        (rec_dir / f"{fault.name}-r{run}.json").write_text(json.dumps(rec))
        return rec
    finally:
        try:
            kube.run([*INJECT, fault.name, "--revert"])
        except subprocess.CalledProcessError as e:  # must not mask Quota
            print(f"revert {fault.name} failed (exit {e.returncode})", file=sys.stderr)
        sweep(kube)


def main(argv=None, kube=None, clock=Clock, rec_dir=ROOT / "eval" / "recordings") -> int:
    kube = kube or Kube()
    p = argparse.ArgumentParser()
    p.add_argument("--runs", type=int, default=3)
    p.add_argument("--faults", default=",".join(FAULTS))
    p.add_argument("--out")
    p.add_argument("--recordings")
    a = p.parse_args(argv)
    date = _iso(clock.now())[:10]
    out = Path(a.out or ROOT / "eval" / "runs" / date)
    names = a.faults.split(",")
    rec_dir = Path(a.recordings or rec_dir)
    for fault in (FAULTS[n] for n in names):
        for run in range(1, a.runs + 1):
            if (rec_dir / f"{fault.name}-r{run}.json").exists():
                print(f"skip {fault.name}-r{run}")
                continue
            try:
                r = run_one(kube, clock, fault, run, rec_dir)
            except Quota as e:
                print(f"LLM quota hit ({str(e)[:200]}); re-run later to resume", file=sys.stderr)
                drain(kube, clock)
                return 3
            print(f"{fault.name}-r{run}: {r['status']} {(r['diagnosis'] or {}).get('category')}")
    recs = [json.loads(f.read_text()) for n in names for run in range(1, a.runs + 1) if (f := rec_dir / f"{n}-r{run}.json").exists()]
    def env(name):
        try:
            return kube.run([*KUBECTL, "-n", "copilot", "exec", "deploy/oncall-copilot", "--", "printenv", name]).strip()
        except Exception:  # noqa: BLE001
            return "?"

    meta = {"env": "k3d", "model": env("LLM_MODEL"), "triage_model": env("TRIAGE_MODEL"), "date": date, "runs": a.runs}
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.jsonl").write_text("".join(json.dumps(r) + "\n" for r in recs))
    (out / "meta.json").write_text(json.dumps(meta))
    metrics = score(recs)
    (out / "metrics.json").write_text(json.dumps(metrics, indent=2))
    (out / "report.md").write_text(render_report(metrics, recs, meta), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    drain(kube, clock)
    return 0


if __name__ == "__main__":
    sys.exit(main())
