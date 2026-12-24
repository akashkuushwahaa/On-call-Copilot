import importlib.util
import json
import subprocess
from pathlib import Path

import pytest

from eval import live
from eval.catalog import FAULTS

ROOT = Path(__file__).parent.parent
SINCE = "2026-01-01T00:00:00"


class FakeClock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


def inc(iid, alertname, status="awaiting_approval", starts="2026-01-01T00:01:00Z", **kw):
    return {"id": iid, "alert": {"alertname": alertname, "starts_at": starts, "pod": "orders-x"}, "status": status, "error": "",
            "diagnosis": {"category": "bad_probe", "action": "rollback", "target": "orders"}, "triage": None, "evidence": {"items": []},
            "diagnosis_raw": {"quotes": []}, "diagnosed_at": 1.0, **kw}


def test_pick_prefers_expected_alert_and_rejects_others():
    f = FAULTS["bad_probe"]
    a, b, c, old = inc("a", f.alert), inc("b", f.alert, starts="2026-01-01T00:02:00Z"), inc("c", "Other"), inc("o", f.alert, starts="2025-01-01T00:00:00Z")
    best, others = live.pick_incident([a, b, c, old], f, SINCE)
    assert best is a and others == [b, c]
    assert live.pick_incident([old], f, SINCE) == (None, [])


class FakeKube:
    """Records every argv; serves redis/alertmanager/deploy answers from simple state."""

    def __init__(self, alert_polls=0, ready=1, incidents=None, pre=None):
        # incidents appear when the fault is injected; pre exist from the start
        self.calls, self.alert_polls, self.ready, self.incidents = [], alert_polls, ready, dict(pre or {})
        self.on_inject = incidents or {}
        self.alert_calls = 0
        self.fail_on = None
        self.late = {}
        self.busy_polls, self.after_drain = 0, {}

    def run(self, argv):
        self.calls.append(argv)
        a = " ".join(argv)
        if "XINFO GROUPS alerts" in a:
            busy = self.busy_polls > 0
            self.busy_polls -= 1
            if not busy:
                self.incidents.update(self.after_drain)
            return f"name\r\ncopilot\r\npending\r\n{int(busy)}\r\nlag\r\n0\r\n"
        if "--scan --pattern" in a:
            pat = argv[-1]
            return "\r\n".join(f"incident:{i}" for i in self.incidents) if pat == "incident:*" else ("dedupe:1\r\n" if pat == "dedupe:*" else "")
        if "redis-cli HGET" in a:
            iid, field = argv[-2].removeprefix("incident:"), argv[-1]
            i = self.incidents[iid]
            if field == "status":
                return i["status"] + "\r\n"
            if field == "alert_json":
                return json.dumps(i["alert"]) + "\r\n"
            if field == "diagnosed_at":
                return "1.0\r\n"
            v = i.get(field.removesuffix("_json"))
            return (json.dumps(v) if v else "") + "\r\n"
        if "httpx" in a:
            self.alert_calls += 1
            return json.dumps([{"labels": {"namespace": "demo"}}] if self.alert_calls <= self.alert_polls else [])
        if "get deploy" in a:
            return json.dumps({"items": [{"spec": {"replicas": 1}, "status": {"readyReplicas": self.ready}}]})
        if "inject.py" in a and not a.endswith(("--revert", "--reset")):
            self.incidents.update(self.on_inject)
        if a.endswith("--revert"):
            self.incidents.update(self.late)
        if "inject.py" in a and self.fail_on and self.fail_on in a:
            raise subprocess.CalledProcessError(1, argv)
        if a.endswith(("printenv LLM_MODEL", "printenv TRIAGE_MODEL")):
            return f"fake-{argv[-1]}\n"
        if "copilot.approve" in a:
            iid, verb = argv[-2:]
            self.incidents[iid]["status"] = "resolved" if verb == "approve" else "rejected"
        return ""

    def writes(self):
        return [" ".join(c) for c in self.calls if "copilot.approve" in " ".join(c) or "inject.py" in " ".join(c)
                or " DEL " in " ".join(c) + " "]


def test_reset_clears_keys_and_waits_for_quiet():
    k = FakeKube(alert_polls=2)
    live.reset(k, clock=FakeClock())
    dels = [c for c in k.calls if "DEL" in c]
    assert [c[-1] for c in dels] == ["dedupe:1"] and any("action_lock:*" in " ".join(c) for c in k.calls)
    assert k.alert_calls == 3


def test_reset_raises_when_demo_not_healthy():
    with pytest.raises(RuntimeError):
        live.reset(FakeKube(ready=0), timeout_s=30, clock=FakeClock())


def _one(tmp_path, k, fault="bad_probe", run=1):
    return live.run_one(k, FakeClock(), FAULTS[fault], run, tmp_path, cost=lambda i: 0.5)


def new_inc(f, status="awaiting_approval"):
    return inc("abc", f.alert, status, starts="2999-01-01T00:00:00Z")


def test_run_approves_via_cli_only(tmp_path):
    f = FAULTS["bad_probe"]
    k = FakeKube(incidents={"abc": new_inc(f), "zzz": inc("zzz", "Other", starts="2999-01-01T00:00:00Z")})
    rec = _one(tmp_path, k)
    w = k.writes()
    assert any("exec deploy/oncall-copilot -- python -m copilot.approve abc approve" in x for x in w)
    assert any("copilot.approve zzz reject" in x for x in w)
    assert all("inject.py" in x or "copilot.approve" in x or "DEL" in x for x in w)
    assert any(x.endswith("bad_probe --revert") for x in w)
    assert rec["outcome"] == "resolved" and rec["cost_usd"] == 0.5
    assert json.loads((tmp_path / "bad_probe-r1.json").read_text())["incident_id"] == "abc"


def test_skip_existing_recording(tmp_path):
    (tmp_path / "bad_probe-r1.json").write_text(json.dumps({"fault": "bad_probe", "status": "diagnosed", "diagnosis": None}))
    k = FakeKube()
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=FakeClock(), rec_dir=tmp_path) == 0
    assert not any("inject.py" in " ".join(c) for c in k.calls)
    assert (tmp_path / "o" / "metrics.json").exists()
    meta = json.loads((tmp_path / "o" / "meta.json").read_text())
    assert meta["model"] == "fake-LLM_MODEL" and meta["triage_model"] == "fake-TRIAGE_MODEL"
    assert "triage_model: fake-TRIAGE_MODEL" in (tmp_path / "o" / "report.md").read_text(encoding="utf-8")


def test_main_recordings_flag_writes_there(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    k = FakeKube(incidents={"abc": new_inc(FAULTS["bad_probe"], "diagnosed")})
    args = ["--runs", "1", "--faults", "bad_probe", "--out", "o", "--recordings", "rec"]
    assert live.main(args, kube=k, clock=FakeClock(), rec_dir=tmp_path / "default") == 0
    assert (tmp_path / "rec" / "bad_probe-r1.json").exists()
    assert not (tmp_path / "default").exists()
    assert (tmp_path / "o" / "results.jsonl").read_text()


def test_quota_error_stops_with_exit_3(tmp_path):
    f = FAULTS["bad_probe"]
    bad = new_inc(f, "failed")
    bad["error"] = "RateLimitError 429 quota"
    k = FakeKube(incidents={"abc": bad})
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=FakeClock(), rec_dir=tmp_path) == 3
    assert not (tmp_path / "bad_probe-r1.json").exists()
    assert any(" ".join(c).endswith("bad_probe --revert") for c in k.calls)


def test_catalog_matches_injector():
    spec = importlib.util.spec_from_file_location("inject", ROOT / "chaos" / "inject.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert set(FAULTS) == set(m.FAULTS)


def test_stale_and_late_approvals_are_swept(tmp_path):
    f = FAULTS["bad_probe"]
    k = FakeKube(incidents={"abc": new_inc(f, "diagnosed")}, pre={"old": inc("old", "Other", starts="2020-01-01T00:00:00Z")})
    k.late = {"late": inc("late", "Other", starts="2999-02-01T00:00:00Z")}
    _one(tmp_path, k)
    w = k.writes()
    assert any("approve old reject" in x for x in w) and any("approve late reject" in x for x in w)
    assert k.incidents["old"]["status"] == "rejected" and k.incidents["late"]["status"] == "rejected"
    rev = max(i for i, x in enumerate(w) if x.endswith("--revert"))
    assert any("approve late reject" in x for x in w[rev:])  # swept after the revert


def test_pick_is_earliest_and_deterministic():
    f = FAULTS["bad_probe"]
    a, b = inc("b", f.alert, starts="2026-01-01T00:01:00Z"), inc("a", f.alert, starts="2026-01-01T00:01:00Z")
    c = inc("c", f.alert, starts="2026-01-01T00:00:30Z")
    assert live.pick_incident([a, b], f, SINCE)[0] is b and live.pick_incident([b, a], f, SINCE)[0] is b
    assert live.pick_incident([a, b, c], f, SINCE)[0] is c


def test_since_has_skew_margin(tmp_path):
    f = FAULTS["bad_probe"]
    clock = FakeClock()
    # an alert starting 10s before the injection (clock skew) is still accepted
    k = FakeKube(incidents={"abc": inc("abc", f.alert, "diagnosed", starts=live._iso(clock.t + 75 - 10))})  # injection follows the 75s flush wait
    assert live.run_one(k, clock, f, 1, tmp_path, cost=lambda i: None)["incident_id"] == "abc"


def test_inject_failure_still_reverts(tmp_path):
    k = FakeKube()
    k.fail_on = "bad_probe"
    with pytest.raises(subprocess.CalledProcessError):
        _one(tmp_path, k)
    assert any(" ".join(c).endswith("bad_probe --revert") for c in k.calls)


def test_revert_failure_does_not_mask_quota(tmp_path):
    f = FAULTS["bad_probe"]
    bad = new_inc(f, "failed")
    bad["error"] = "429"
    k = FakeKube(incidents={"abc": bad})
    k.fail_on = "--revert"
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=FakeClock(), rec_dir=tmp_path) == 3


def test_reset_waits_for_alertmanager_flush_after_quiet():
    for kw, want in (({}, 75), ({"am_flush_s": 5}, 5)):
        clock = FakeClock()
        start = clock.t
        live.reset(FakeKube(), clock=clock, **kw)
        assert clock.t - start == want


def test_incident_wait_outlasts_a_slow_diagnosis(tmp_path):
    clock = FakeClock()
    start = clock.t
    rec = live.run_one(FakeKube(), clock, FAULTS["bad_probe"], 1, tmp_path, cost=lambda i: None)
    assert clock.t - start == 75 + 1200  # flush wait, then the incident wait
    assert rec["extras"] == ["no incident for the expected alert within 1200s"]


@pytest.mark.parametrize("busy, waited", [(3, 30), (10**6, 300)])
def test_main_drains_the_stream_then_sweeps_late_incidents(tmp_path, busy, waited):
    (tmp_path / "bad_probe-r1.json").write_text(json.dumps({"fault": "bad_probe", "status": "diagnosed", "diagnosis": None}))
    k = FakeKube()
    k.busy_polls = busy
    k.after_drain = {"late": inc("late", "Other")}
    if waited == 300:  # never drains: give up after the bound and still sweep
        k.incidents = {"late": inc("late", "Other")}
    clock = FakeClock()
    start = clock.t
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=clock, rec_dir=tmp_path) == 0
    assert clock.t - start == waited
    assert k.incidents["late"]["status"] == "rejected"
