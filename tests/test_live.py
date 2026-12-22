import importlib.util
import json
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
    assert best is b and others == [a, c]
    assert live.pick_incident([old], f, SINCE) == (None, [])


class FakeKube:
    """Records every argv; serves redis/alertmanager/deploy answers from simple state."""

    def __init__(self, alert_polls=0, ready=1, incidents=None):
        self.calls, self.alert_polls, self.ready, self.incidents = [], alert_polls, ready, incidents or {}
        self.alert_calls = 0

    def run(self, argv):
        self.calls.append(argv)
        a = " ".join(argv)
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
    assert w[-1].endswith("bad_probe --revert")
    assert rec["outcome"] == "resolved" and rec["cost_usd"] == 0.5
    assert json.loads((tmp_path / "bad_probe-r1.json").read_text())["incident_id"] == "abc"


def test_skip_existing_recording(tmp_path):
    (tmp_path / "bad_probe-r1.json").write_text(json.dumps({"fault": "bad_probe", "status": "diagnosed", "diagnosis": None}))
    k = FakeKube()
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=FakeClock(), rec_dir=tmp_path) == 0
    assert not any("inject.py" in " ".join(c) for c in k.calls)
    assert (tmp_path / "o" / "metrics.json").exists()


def test_quota_error_stops_with_exit_3(tmp_path):
    f = FAULTS["bad_probe"]
    bad = new_inc(f, "failed")
    bad["error"] = "RateLimitError 429 quota"
    k = FakeKube(incidents={"abc": bad})
    assert live.main(["--runs", "1", "--faults", "bad_probe", "--out", str(tmp_path / "o")], kube=k, clock=FakeClock(), rec_dir=tmp_path) == 3
    assert not (tmp_path / "bad_probe-r1.json").exists()
    assert " ".join(k.calls[-1]).endswith("bad_probe --revert")


def test_catalog_matches_injector():
    spec = importlib.util.spec_from_file_location("inject", ROOT / "chaos" / "inject.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    assert set(FAULTS) == set(m.FAULTS)
