import json
import random
from pathlib import Path

import pytest

from copilot.llm import TRIAGE_PROMPT, _alert_json
from copilot.models import Alert
from finetune.dataset import FAULTS, augment, build, to_chat

EVAL_DIR = Path(__file__).parent.parent / "eval" / "recordings"


def alert(pod="orders-5974c588f8-abcde", fp="aaaa", at="2026-01-01T00:00:00Z", desc="p90 latency is 2.35s"):
    return {
        "fingerprint": fp,
        "alertname": "DemoHighLatency",
        "namespace": "demo",
        "pod": pod,
        "labels": {"alertname": "DemoHighLatency", "pod": pod or "", "instance": "10.42.0.197:8080"},
        "annotations": {"description": desc, "summary": f"Pod demo/{pod} is slow"},
        "starts_at": at,
    }


def rules(groups=10, per_group=2):
    return [{"group": f"g{g}", "alert": f"Upstream{g}x{i}", "labels": {"severity": "warning"},
             "annotations": {"description": f"Job {{{{ $labels.job }}}} on {{{{$labels.pod}}}} is at {{{{ $value }}}} ({g}/{i})",
                             "summary": "Something upstream."}}
            for g in range(groups) for i in range(per_group)]


def sources(tmp_path, extra=(), families=10, upstream=None):
    """Harvest dir with `families` real alerts per fault, baseline dir with one null and one `extra` per item,
    upstream rules: 10 groups of 2, so 14 rules train and 6 (g2, g5, g8) are held out."""
    harvest, baseline = tmp_path / "real", tmp_path / "baseline"
    (tmp_path / "rules.json").write_text(json.dumps(rules() if upstream is None else upstream))
    harvest.mkdir()
    baseline.mkdir()
    for n, fault in enumerate(FAULTS):
        alerts = [alert(f"svc{n}-5974c588f8-pod{i:02}", f"fp{n}-{i}", f"2026-01-{n + 1:02}T00:{i:02}:00Z") for i in range(families)]
        (harvest / f"{fault}-h1.json").write_text(json.dumps({"fault": fault, "round": 1, "alerts": alerts}))
    (baseline / "null.json").write_text(json.dumps({"fault": "oom", "alert": None}))
    for i, a in enumerate(extra):
        (baseline / f"x{i}.json").write_text(json.dumps({"fault": "oom", "alert": a}))
    return {"harvest_dir": harvest, "baseline_dir": baseline, "eval_dir": EVAL_DIR, "rules_path": tmp_path / "rules.json"}


def parsed(example):
    return json.loads(example["messages"][1]["content"])


def fault_of(example):
    return json.loads(example["messages"][2]["content"])["category"]


def eval_alerts():
    return [json.loads(p.read_text(encoding="utf-8"))["alert"] for p in EVAL_DIR.glob("*.json")]


def test_to_chat_shape():
    a = alert()
    system, user, assistant = to_chat(a, "oom")["messages"]
    assert system == {"role": "system", "content": TRIAGE_PROMPT}
    assert user == {"role": "user", "content": _alert_json(Alert(**a))}  # what copilot.llm.triage sends
    assert assistant["role"] == "assistant"
    assert json.loads(assistant["content"]) == {"category": "oom", "confidence": 0.9}
    assert len(to_chat(a, None)["messages"]) == 2


def test_augment_keeps_deployment_prefix():
    a = alert()
    b = augment(a, random.Random(1))
    prefix, rs, suffix = b["pod"].split("-")
    assert prefix == "orders" and rs != "5974c588f8" and suffix != "abcde"
    assert b["labels"]["pod"] == b["pod"]
    assert b["annotations"]["summary"] == f"Pod demo/{b['pod']} is slow"
    assert (b["alertname"], b["namespace"]) == (a["alertname"], a["namespace"])
    assert b["fingerprint"] != a["fingerprint"]
    assert a == alert()  # input untouched


def test_augment_jitters_numbers_only_in_annotations():
    a = alert(desc="p90 latency is 2.35s")
    values = set()
    for seed in range(50):
        b = augment(a, random.Random(seed))
        head, value = b["annotations"]["description"].rsplit(" ", 1)
        assert head == "p90 latency is" and value.endswith("s")
        assert abs(float(value[:-1]) - 2.35) <= 0.3 * 2.35
        values.add(value)
        assert b["labels"]["instance"] == a["labels"]["instance"]
        assert b["starts_at"] == a["starts_at"]
    assert len(values) > 10
    # HTTP status codes name the signal, and integer flags must stay integers
    b = augment(alert(desc="502 ratio is 1"), random.Random(3))
    assert b["annotations"]["description"] == "502 ratio is 1"
    for seed in range(20):
        b = augment(alert(desc="returns many 500s and 404s, 503 ratio"), random.Random(seed))
        assert b["annotations"]["description"] == "returns many 500s and 404s, 503 ratio"


def test_build_is_balanced_and_deterministic(tmp_path):
    src = sources(tmp_path)
    train, val = build(**src)
    counts = {f: sum(fault_of(e) == f for e in train + val) for f in (*FAULTS, "unknown")}
    assert counts == dict.fromkeys((*FAULTS, "unknown"), 60)
    assert (len(train), len(val)) == (594, 66)
    # val holds whole real-alert families; starts_at survives augmentation, so it identifies the family
    assert not {parsed(e)["starts_at"] for e in train} & {parsed(e)["starts_at"] for e in val}
    assert {fault_of(e) for e in val} == {*FAULTS, "unknown"}
    assert (train, val) == build(**src)


@pytest.mark.parametrize("families", [2, 3, 4, 10])
def test_split_is_sized_by_examples(tmp_path, families):
    train, val = build(**sources(tmp_path, families=families))
    for fault in (*FAULTS, "unknown"):
        assert (sum(fault_of(e) == fault for e in train), sum(fault_of(e) == fault for e in val)) == (54, 6)
    assert not {parsed(e)["starts_at"] for e in train} & {parsed(e)["starts_at"] for e in val}


def test_single_family_stays_in_train(tmp_path):
    train, val = build(**sources(tmp_path, families=1))
    assert (len(train), len(val)) == (654, 6)  # the 6 are unknown: 16 upstream rules
    assert {fault_of(e) for e in val} == {"unknown"}


@pytest.mark.parametrize("pod", ["db-0", None])
def test_output_that_reads_like_an_eval_alert_raises(tmp_path, pod):
    # augmentation cannot rename these pods, so only fingerprint and starts_at would differ
    held = alert(pod, "held", "2026-02-01T00:00:00Z", desc="Last termination reason is OOMKilled (value 1)")
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()
    (eval_dir / "a.json").write_text(json.dumps({"fault": "oom", "alert": held}))
    planted = dict(held, fingerprint="other", starts_at="2026-03-01T00:00:00Z")
    src = sources(tmp_path, extra=[planted]) | {"eval_dir": eval_dir}
    with pytest.raises(ValueError, match="leak"):
        build(**src)


def test_build_needs_every_fault(tmp_path):
    src = sources(tmp_path)
    (src["harvest_dir"] / "bad_image-h1.json").unlink()
    with pytest.raises(ValueError, match="bad_image"):
        build(**src)


def test_no_eval_leakage(tmp_path):
    held = eval_alerts()
    # Same long-lived pod as an eval alert but another firing: same fingerprint, not a leak.
    refire = dict(held[0], starts_at="2026-01-01T00:00:00Z")
    train, val = build(**sources(tmp_path, extra=[refire]))
    fps = {a["fingerprint"] for a in held}
    keys = {(a["pod"], a["starts_at"]) for a in held}
    for e in train + val:
        a = parsed(e)
        assert a["fingerprint"] not in fps
        assert (a["pod"], a["starts_at"]) not in keys


@pytest.mark.parametrize("change", [{}, {"fingerprint": "other"}, {"pod": "orders-1-other"}])
def test_planted_eval_alert_raises(tmp_path, change):
    planted = dict(eval_alerts()[0], **change)
    with pytest.raises(ValueError, match="leak"):
        build(**sources(tmp_path, extra=[planted]))


def test_build_includes_unknown_class(tmp_path):
    train, val = build(**sources(tmp_path))
    unknown = [e for e in train + val if fault_of(e) == "unknown"]
    assert len(unknown) == 60
    assert {e["messages"][2]["content"] for e in unknown} == {json.dumps({"category": "unknown", "confidence": 0.9})}
    names = {parsed(e)["alertname"] for e in unknown}
    assert names <= {r["alert"] for r in rules() if r["group"] not in ("g2", "g5", "g8")}
    # val holds whole rules
    by_split = [{parsed(e)["alertname"] for e in s if fault_of(e) == "unknown"} for s in (train, val)]
    assert by_split[1] and not by_split[0] & by_split[1]


def test_build_rejects_heldout_unknown_in_training(tmp_path):
    upstream = rules()
    upstream[0] = dict(upstream[0], alert=upstream[4]["alert"])  # g0 (train) reuses an alertname of g2 (held out)
    with pytest.raises(ValueError, match="leak"):
        build(**sources(tmp_path, upstream=upstream))
