"""Build the triage fine-tuning set from real alerts: uv run python -m finetune.dataset"""

import json
import random
import re
from pathlib import Path
from typing import get_args

from copilot.llm import TRIAGE_PROMPT, _alert_json
from copilot.models import Alert, Category
from finetune.unknown_alerts import RULES_PATH, load_rules, split, to_alert

ROOT = Path(__file__).parent.parent
HARVEST_DIR = ROOT / "finetune" / "data" / "real"
BASELINE_DIR = ROOT / "eval" / "runs" / "2026-12-22-baseline" / "recordings"
EVAL_DIR = ROOT / "eval" / "recordings"
OUT_DIR = ROOT / "finetune" / "data"

FAULTS = tuple(c for c in get_args(Category) if c != "unknown")  # the demo faults; "unknown" comes from upstream rules
K8S_CHARS = "bcdfghjklmnpqrstvwxz2456789"  # alphabet of generated pod-name suffixes
# A measured value: not part of a name (pod, p90) and not an HTTP status code ("500s", "502 ratio").
NUMBER = re.compile(r"(?<![\w.-])(?![45]\d\d(?:s\b| ratio))\d+(?:\.\d+)?(?!\.?\d|-)")


def to_chat(alert: dict, fault: str | None) -> dict:
    messages = [
        {"role": "system", "content": TRIAGE_PROMPT},
        # byte-identical to what copilot.llm.triage sends
        {"role": "user", "content": _alert_json(Alert(**alert))},
    ]
    if fault is not None:
        messages.append({"role": "assistant", "content": json.dumps({"category": fault, "confidence": 0.9})})
    return {"messages": messages}


def augment(alert: dict, rng: random.Random) -> dict:
    """Same incident, new pod name, fingerprint and measured values."""

    def jitter(m: re.Match) -> str:
        old = float(m[0])
        decimals = len(m[0].partition(".")[2])
        new = round(old * rng.uniform(0.7, 1.3), decimals)  # integer flags like "1" round back to themselves
        return f"{new:.{decimals}f}" if abs(new - old) <= 0.3 * old else m[0]

    out = {
        **alert,
        "fingerprint": f"{rng.getrandbits(64):016x}",
        "labels": dict(alert["labels"]),
        "annotations": {k: NUMBER.sub(jitter, v) for k, v in alert["annotations"].items()},
    }
    old = alert["pod"]
    if old and old.count("-") >= 2:  # <deployment>-<replicaset>-<suffix>
        prefix, rs, suffix = old.rsplit("-", 2)
        new = "-".join([prefix] + ["".join(rng.choices(K8S_CHARS, k=len(s))) for s in (rs, suffix)])
        out["pod"] = new
        for field in ("labels", "annotations"):
            out[field] = {k: v.replace(old, new) for k, v in out[field].items()}
    return out


def _load(directory: Path) -> list[tuple[str, dict]]:
    """(fault, alert) pairs from harvest files ({"alerts": [...]}) or recordings ({"alert": ...|null})."""
    pairs = []
    for path in sorted(directory.glob("*.json")):
        data = json.loads(path.read_text(encoding="utf-8"))
        pairs += [(data["fault"], a) for a in data.get("alerts", [data.get("alert")]) if a]
    return pairs


def _firings(alert: dict) -> set:
    # A long-lived pod keeps its fingerprint across incidents, so identity includes the firing time.
    return {("pod", alert["pod"], alert["starts_at"]), ("fp", alert["fingerprint"], alert["starts_at"])}


def _content(user_message: str) -> dict:
    """What the model reads, minus the fields that differ between any two firings."""
    return {k: v for k, v in json.loads(user_message).items() if k not in ("fingerprint", "starts_at")}


def build(
    per_fault: int = 60,
    val_frac: float = 0.1,
    seed: int = 7,
    harvest_dir: Path = HARVEST_DIR,
    baseline_dir: Path = BASELINE_DIR,
    eval_dir: Path = EVAL_DIR,
    rules_path: Path = RULES_PATH,
) -> tuple[list, list]:
    eval_alerts = [a for _, a in _load(eval_dir)]
    held_out = set().union(*map(_firings, eval_alerts))
    if not held_out:
        raise ValueError(f"no eval alerts in {eval_dir}, cannot check for leaks")
    real = {fault: [] for fault in FAULTS}
    for fault, alert in _load(harvest_dir) + _load(baseline_dir):
        if _firings(alert) & held_out:
            raise ValueError(f"leak: held-out eval alert in training sources: {alert['pod']} {alert['starts_at']}")
        real[fault].append(alert)
    if missing := [f for f, alerts in real.items() if not alerts]:
        raise ValueError(f"no real alerts for: {', '.join(missing)}")
    real["unknown"], heldout_rules = split(load_rules(rules_path))
    if leaked := {r["alert"] for r in heldout_rules} & {r["alert"] for r in real["unknown"]}:
        raise ValueError(f"leak: held-out upstream alerts in training rules: {', '.join(sorted(leaked))}")

    rng = random.Random(seed)
    train, val = [], []
    for fault, alerts in real.items():
        rng.shuffle(alerts)
        # val gets whole families (upstream rules for unknown); a fault with a single real alert stays in train
        n_val = min(len(alerts) - 1, max(1, round(val_frac * len(alerts))))
        for part, families, count in (
            (val, alerts[:n_val], round(val_frac * per_fault) if n_val else 0),
            (train, alerts[n_val:], per_fault - (round(val_frac * per_fault) if n_val else 0)),
        ):
            make = to_alert if fault == "unknown" else augment
            part += [to_chat(make(families[i % len(families)], rng), fault) for i in range(count)]
    held_text = [_content(_alert_json(Alert(**a))) for a in eval_alerts]
    if any(_content(e["messages"][1]["content"]) in held_text for e in train + val):
        raise ValueError("leak: a generated example reads the same as a held-out eval alert")
    return train, val


def main() -> None:
    for name, examples in zip(("train", "val"), build()):
        path = OUT_DIR / f"{name}.jsonl"
        path.write_text("".join(json.dumps(e) + "\n" for e in examples), encoding="utf-8", newline="\n")
        print(f"{name}: {len(examples)} -> {path}")


if __name__ == "__main__":
    main()
