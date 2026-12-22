import json

from langgraph.checkpoint.memory import InMemorySaver

from copilot.models import Diagnosis
from eval.catalog import FAULTS
from eval.replay import main, replay_one

QUOTE = "OOMKilled exit code 137"


def rec(fault="oom"):
    return {"fault": fault, "run": 1,
            "alert": {"fingerprint": "f", "alertname": FAULTS[fault].alert, "namespace": "demo", "pod": "api-1",
                      "labels": {}, "annotations": {}, "starts_at": "2026-01-01T00:00:00"},
            "triage": {"category": "oom", "confidence": 0.9},
            "evidence": {"items": [{"source": "pod", "text": QUOTE}]}}


class LLM:
    def __init__(self, d):
        self.d, self.msgs = d, []

    def with_structured_output(self, _s):
        return self

    def invoke(self, msgs):
        self.msgs = msgs
        return self.d


def diag(cat="oom", action="rollback", target="orders"):
    return Diagnosis(category=cat, root_cause="x", quotes=[QUOTE], action=action, target=target)


def test_replay_makes_zero_writes():
    rc = rec()
    rc["evidence"]["items"].append({"source": "rollouts/orders", "text": "rev 2"})
    r = replay_one(rc, LLM(diag(cat="bad_deploy_crash", action="rollback", target="orders")), InMemorySaver())
    assert r["status"] == "awaiting_approval" and r["writes"] == 0 and r["diagnosis_raw"]["action"] == "rollback"


def test_replay_uses_recorded_triage():
    llm = LLM(diag())
    replay_one(rec(), llm, InMemorySaver())
    assert "Triage suggested: oom" in llm.msgs[0].content


def test_failed_recording_still_scored():
    r = replay_one({"fault": "oom", "alert": None, "evidence": None, "triage": None}, LLM(diag()), InMemorySaver())
    assert r["status"] == "failed"


def _setup(tmp_path, th):
    d = tmp_path / "r"
    d.mkdir()
    f = FAULTS["oom"]
    (d / "a.json").write_text(json.dumps(rec()))
    (tmp_path / "t.json").write_text(json.dumps(th))
    return ["--recordings", str(d), "--thresholds", str(tmp_path / "t.json")], LLM(diag(action="none", target=None) if f.action == "none" else diag(action=f.action, target="api-1"))


ONE = {"category_accuracy": 1, "evidence_precision": 1, "action_accuracy": 1}


def test_gate_passes_at_threshold(tmp_path):
    args, llm = _setup(tmp_path, ONE)
    assert main(args, llm) == 0


def test_gate_fails_below_threshold(tmp_path):
    args, _ = _setup(tmp_path, ONE)
    assert main(args, LLM(diag(cat="unknown", action="none", target=None))) == 1


def test_empty_recordings_exit_2(tmp_path):
    (tmp_path / "r").mkdir()
    assert main(["--recordings", str(tmp_path / "r")], LLM(diag())) == 2


def test_writes_counted_when_graph_raises(tmp_path, monkeypatch):
    import eval.replay as rp

    def fake(_t, _d, _g, _n, act, *_a):
        class G:
            def invoke(self, *_):
                act(None, None)
                raise RuntimeError("boom")
        return G()

    monkeypatch.setattr(rp, "build_graph", fake)
    assert replay_one(rec(), LLM(diag()), InMemorySaver())["writes"] == 1
    args, llm = _setup(tmp_path, {"category_accuracy": 0, "evidence_precision": 0, "action_accuracy": 0})
    assert main(args, llm) == 1


def test_missing_threshold_key_fails_closed(tmp_path):
    import pytest
    args, llm = _setup(tmp_path, {"category_accuracy": 0})
    with pytest.raises(KeyError):
        main(args, llm)
