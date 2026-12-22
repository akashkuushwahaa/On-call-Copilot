import importlib.util
import json
from pathlib import Path

spec = importlib.util.spec_from_file_location("inject", Path(__file__).parent.parent / "chaos" / "inject.py")
inject = importlib.util.module_from_spec(spec)
spec.loader.exec_module(inject)

ANN = "chaos.oncall/injected-revision"


class Fake:
    def __init__(self, revision="3", annotation=""):
        self.calls, self.revision, self.annotation = [], revision, annotation

    def __call__(self, argv):
        self.calls.append(argv)
        a = " ".join(argv)
        if "get pod" in a:
            return "orders-abc"
        if "get deploy/orders" in a:
            return self.annotation if "injected-revision" in a else self.revision
        if "get deploy/orders" not in a and "get deploy" in a:
            return self.revision
        return ""

    def has(self, *words):
        return any(all(w in " ".join(c) for w in words) for c in self.calls)


def setup(monkeypatch, **kw):
    f = Fake(**kw)
    monkeypatch.setattr(inject, "RUN", f)
    monkeypatch.setattr(inject, "SLEEP", lambda s: None)
    return f


def test_all_ten_faults_present():
    assert set(inject.FAULTS) == {
        "oom", "bad_deploy_crash", "bad_image", "bad_deploy_errors", "bad_probe",
        "dependency_down", "cpu_saturation", "resource_exhaustion", "slow_dependency", "disk_pressure"}


def test_config_fault_records_injected_revision(monkeypatch):
    f = setup(monkeypatch, revision="7")
    inject.inject("bad_image")
    assert f.has("set image", "does-not-exist")
    assert f.has("annotate", "deploy/orders", f"{ANN}=7")


def test_config_revert_undoes_only_if_revision_unchanged(monkeypatch):
    f = setup(monkeypatch, revision="7", annotation="7")
    inject.revert("bad_image")
    assert f.has("rollout undo", "deploy/orders")
    assert f.has("annotate", f"{ANN}-")
    f = setup(monkeypatch, revision="8", annotation="7")
    inject.revert("bad_image")
    assert not f.has("rollout undo")
    assert f.has("annotate", f"{ANN}-")


def test_runtime_fault_execs_into_one_pod(monkeypatch):
    f = setup(monkeypatch)
    inject.inject("oom")
    assert f.has("exec", "orders-abc", "-n demo", "-- python -c", "POST", "/fault/leak") or \
        f.has("exec", "orders-abc", "python", "-c", "/fault/leak")


def test_runtime_revert_deletes_pods(monkeypatch):
    f = setup(monkeypatch)
    inject.revert("slow_dependency")
    assert f.calls[-1][-6:] == ["delete", "pod", "-l", "app=inventory", "-n", "demo"] or \
        f.has("delete pod -l app=inventory -n demo")


def test_dependency_down_scales(monkeypatch):
    f = setup(monkeypatch)
    inject.inject("dependency_down")
    assert f.has("scale deploy/inventory", "--replicas=0")
    inject.revert("dependency_down")
    assert f.has("scale deploy/inventory", "--replicas=1")


def test_reset_restores_baseline(monkeypatch):
    f = setup(monkeypatch)
    inject.reset()
    for d in ("frontend", "orders", "inventory"):
        assert f.has("scale", f"deploy/{d}", "--replicas=1")
        assert f.has("rollout status", f"deploy/{d}")
    assert f.has("delete pod", "status.phase=Failed")
    assert f.has("delete pod", "status.phase=Succeeded")


class TickFake:
    """Fake kubectl holding the chaos-state ConfigMap; records every call."""

    def __init__(self, data=None):
        self.data, self.calls = data, []

    def __call__(self, argv):
        self.calls.append(argv)
        a = " ".join(argv)
        if "get configmap chaos-state" in a:
            return json.dumps({"data": self.data}) if self.data is not None else ""
        if "create configmap chaos-state" in a:
            self.data = {}
        if " patch configmap chaos-state" in a:
            self.data.update(json.loads(argv[argv.index("-p") + 1])["data"])
        return "1" if "jsonpath" in a else ""

    def has(self, *words):
        return any(all(w in " ".join(c) for w in words) for c in self.calls)


def tick(monkeypatch, data, now, choice="bad_image"):
    f = TickFake(data)
    monkeypatch.setattr(inject, "RUN", f)
    monkeypatch.setattr(inject, "SLEEP", lambda s: None)
    monkeypatch.setattr(inject, "NOW", lambda: now)
    monkeypatch.setattr(inject, "CHOOSE", lambda names: choice)
    inject.chaos_tick(180, 45)
    return f


def test_tick_skips_while_fault_active_and_young(monkeypatch):
    f = tick(monkeypatch, {"fault": "bad_image", "injected_at": "1000", "last_injected_at": "1000"}, 1000 + 44 * 60)
    assert not f.has("set image") and not f.has("rollout") and not f.has(" patch configmap")


def test_tick_reverts_after_45_min_and_clears_fault(monkeypatch):
    f = tick(monkeypatch, {"fault": "dependency_down", "injected_at": "1000", "last_injected_at": "1000"}, 1000 + 45 * 60)
    assert f.has("scale", "deploy/inventory", "--replicas=1")  # revert
    assert f.has("rollout status")  # reset
    assert f.data["fault"] == ""


def test_tick_waits_for_interval(monkeypatch):
    f = tick(monkeypatch, {"fault": "", "injected_at": "", "last_injected_at": "1000"}, 1000 + 179 * 60)
    assert not f.has("set image") and not f.has(" patch configmap")


def test_tick_injects_one_random_fault(monkeypatch):
    f = tick(monkeypatch, {"fault": "", "injected_at": "", "last_injected_at": "1000"}, 1000 + 180 * 60, "bad_probe")
    assert f.has("patch deploy/orders", "readinessProbe") and not f.has("set image")
    assert f.data == {"fault": "bad_probe", "injected_at": str(1000 + 180 * 60), "last_injected_at": str(1000 + 180 * 60)}


def test_tick_creates_state_when_missing(monkeypatch):
    f = tick(monkeypatch, None, 20000)
    assert f.has("create configmap chaos-state") and f.data["fault"] == "bad_image"


def test_tick_records_fault_even_when_inject_raises(monkeypatch):
    def boom(name):
        raise RuntimeError("annotate failed")

    monkeypatch.setattr(inject, "inject", boom)
    f = TickFake({"fault": "", "injected_at": "", "last_injected_at": ""})
    monkeypatch.setattr(inject, "RUN", f)
    monkeypatch.setattr(inject, "NOW", lambda: 20000)
    monkeypatch.setattr(inject, "CHOOSE", lambda names: "bad_image")
    try:
        inject.chaos_tick(180, 45)
    except RuntimeError:
        pass
    assert f.data["fault"] == "bad_image" and f.data["injected_at"] == "20000"
    monkeypatch.undo()
    f2 = tick(monkeypatch, f.data, 20000 + 45 * 60)
    assert f2.has("rollout status") and f2.data["fault"] == ""


def test_tick_reverts_active_fault_with_missing_injected_at(monkeypatch):
    f = tick(monkeypatch, {"fault": "dependency_down", "injected_at": "", "last_injected_at": "1000"}, 5000)
    assert f.has("rollout status") and f.data["fault"] == ""
