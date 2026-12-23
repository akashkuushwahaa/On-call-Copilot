import json
import subprocess
from pathlib import Path

import pytest
from test_live import FakeClock

from copilot.models import Alert
from eval import harvest
from eval.catalog import FAULTS


def am(alertname, fp, namespace="demo", state="active"):
    return {"fingerprint": fp, "startsAt": "2026-01-01T00:00:00Z", "annotations": {"summary": "s"},
            "labels": {"alertname": alertname, "namespace": namespace, "pod": f"orders-{fp}"}, "status": {"state": state}}


class FakeKube:
    """The demo namespace fires `alerts` from inject until revert/reset."""

    def __init__(self, alerts=()):
        self.alerts, self.firing, self.calls, self.fail_on = list(alerts), False, [], None

    def run(self, argv):
        a = " ".join(argv)
        self.calls.append(a)
        if self.fail_on and a.endswith(self.fail_on):
            raise subprocess.CalledProcessError(1, argv)
        if "get --raw" in a:
            return json.dumps(self.alerts if self.firing else [])
        if "get deploy" in a:
            return json.dumps({"items": [{"spec": {"replicas": 1}, "status": {"readyReplicas": 1}}]})
        if "inject.py" in a:
            self.firing = not a.endswith(("--revert", "--reset"))
        return ""


UP = "-n copilot scale deploy/oncall-copilot --replicas=1"
DOWN = "-n copilot scale deploy/oncall-copilot --replicas=0"


def test_harvest_keeps_only_expected_alert(tmp_path):
    k = FakeKube([am("DemoPodNotReady", "a"), am("DemoImagePullFailing", "b"), am("DemoImagePullFailing", "c", "other"),
                  am("DemoImagePullFailing", "d", state="suppressed")])
    path = harvest.harvest_one(k, FakeClock(), FAULTS["bad_image"], 1, tmp_path)
    assert path == tmp_path / "bad_image-h1.json"
    data = json.loads(path.read_text())
    assert (data["fault"], data["round"]) == ("bad_image", 1)
    assert not list(tmp_path.glob("*.tmp"))
    [alert] = data["alerts"]
    assert Alert(**alert) == Alert(fingerprint="b", alertname="DemoImagePullFailing", namespace="demo", pod="orders-b",
                                   labels=am("DemoImagePullFailing", "b")["labels"], annotations={"summary": "s"},
                                   starts_at="2026-01-01T00:00:00Z")
    assert k.calls[-1].endswith("bad_image --revert")
    assert not any(" exec " in c for c in k.calls)


def test_harvest_scales_copilot_back_on_crash(tmp_path):
    k = FakeKube()
    k.fail_on = "inject.py bad_image"  # only the inject, not the revert
    with pytest.raises(subprocess.CalledProcessError):
        harvest.main(["--rounds", "1", "--faults", "bad_image"], kube=k, clock=FakeClock(), out_dir=tmp_path)
    assert any(c.endswith("bad_image --revert") for c in k.calls)
    assert k.calls[-1].endswith(UP)
    assert next(i for i, c in enumerate(k.calls) if c.endswith(DOWN)) < next(i for i, c in enumerate(k.calls) if "inject.py" in c)


def test_main_scales_back_even_if_final_reset_fails(tmp_path):
    k = FakeKube()
    k.fail_on = "--reset"
    with pytest.raises(subprocess.CalledProcessError):
        harvest.main(["--rounds", "1", "--faults", "bad_image"], kube=k, clock=FakeClock(), out_dir=tmp_path)
    assert k.calls[-1].endswith(UP)


def test_harvest_skips_existing_round(tmp_path):
    (tmp_path / "bad_image-h1.json").write_text("{}")
    k = FakeKube()
    assert harvest.main(["--rounds", "1", "--faults", "bad_image"], kube=k, clock=FakeClock(), out_dir=tmp_path) == 0
    assert not any(c.endswith("inject.py bad_image") for c in k.calls)
    assert k.calls[-1].endswith(UP)


def test_harvest_timeout_writes_nothing(tmp_path):
    k, clock = FakeKube([am("DemoPodNotReady", "a")]), FakeClock()
    start = clock.t
    assert harvest.harvest_one(k, clock, FAULTS["bad_image"], 1, tmp_path) is None
    assert clock.t - start == 75 + 600  # flush wait, then the alert wait
    assert not list(tmp_path.iterdir())
    assert k.calls[-1].endswith("bad_image --revert")


def test_harvest_interrupted_write_is_not_resumed_as_done(tmp_path, monkeypatch):
    def killed(self, target):
        raise KeyboardInterrupt

    monkeypatch.setattr(Path, "replace", killed)
    with pytest.raises(KeyboardInterrupt):
        harvest.harvest_one(FakeKube([am("DemoImagePullFailing", "b")]), FakeClock(), FAULTS["bad_image"], 1, tmp_path)
    assert not (tmp_path / "bad_image-h1.json").exists()
