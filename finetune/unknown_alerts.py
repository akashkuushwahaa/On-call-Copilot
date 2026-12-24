"""Alerts the demo faults don't cover, from kube-prometheus-stack's default rules, for the `unknown` class.

finetune/data/upstream_rules.json holds the alerting rules of `helm template kps kube-prometheus-stack --version
96.5.0` (scripts/install-stack.sh). Write the held-out eval set: uv run python -m finetune.unknown_alerts"""

import json
import random
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).parent.parent
RULES_PATH = ROOT / "finetune" / "data" / "upstream_rules.json"
EVAL_OUT = ROOT / "eval" / "unknown_alerts"

NAMESPACES = ["default", "kube-system", "monitoring", "payments", "web"]
VALUES = {  # plausible values for the labels the rules' annotations name most
    "cluster": ["prod", "staging", "eu-1"],
    "instance": ["10.42.0.12:9100", "10.42.1.7:10250", "192.168.1.20:2379"],
    "job": ["node-exporter", "kubelet", "apiserver", "kube-state-metrics"],
    "node": ["worker-1", "worker-2", "control-plane-0"],
    "device": ["sda1", "nvme0n1p2", "eth0"],
    "mountpoint": ["/", "/var/lib/kubelet", "/data"],
    "container": ["app", "sidecar", "prometheus"],
}
LABEL = re.compile(r"\{\{-?\s*\$labels\.(\w+)\s*-?\}\}")
WITH = re.compile(r"\{\{-?\s*with .*?\{\{-?\s*end\s*-?\}\}", re.DOTALL)  # optional suffixes like " on cluster X"
TAG = re.compile(r"\{\{.*?\}\}", re.DOTALL)


def load_rules(path: Path = RULES_PATH) -> list[dict]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _pod(rng: random.Random) -> str:
    word = rng.choice(["api", "orders", "checkout", "worker", "cache", "auth"])
    rs = "".join(rng.choices("0123456789abcdef", k=10))
    return f"{word}-{rs}-{''.join(rng.choices('bcdfghjklmnpqrstvwxz2456789', k=5))}"


def to_alert(rule: dict, rng: random.Random) -> dict:
    text = json.dumps(rule["annotations"])
    values = {"namespace": rng.choice(NAMESPACES)}
    for name in sorted(set(LABEL.findall(text)) - set(values)):
        values[name] = _pod(rng) if name == "pod" else rng.choice(VALUES.get(name, [f"{name}-{rng.randint(1, 9)}"]))

    def fill(s: str) -> str:
        s = WITH.sub("", LABEL.sub(lambda m: values[m[1]], s))
        def value(m: re.Match) -> str:  # a measured value, or nothing
            if not re.search(r"\$value|printf|humanize", m[0]):
                return ""
            return f"{rng.uniform(1, 100):.2f}" + ("%" if "Percentage" in m[0] else "s" if "Duration" in m[0] else "")

        return TAG.sub(value, s)

    start = datetime(2026, 12, 1, tzinfo=UTC) + timedelta(milliseconds=rng.randrange(30 * 86_400_000))
    return {
        "fingerprint": f"{rng.getrandbits(64):016x}",
        "alertname": rule["alert"],
        "namespace": values["namespace"],
        "pod": values.get("pod"),
        "labels": {**rule["labels"], **values, "alertname": rule["alert"]},
        "annotations": {k: fill(v) for k, v in rule["annotations"].items()},
        "starts_at": start.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
    }


def split(rules: list[dict]) -> tuple[list[dict], list[dict]]:
    """Whole groups: sorted by name, every 3rd (index % 3 == 2) is held out for eval."""
    groups = sorted({r["group"] for r in rules})
    held = {g for i, g in enumerate(groups) if i % 3 == 2}
    rules = sorted(rules, key=lambda r: json.dumps(r, sort_keys=True))
    return [r for r in rules if r["group"] not in held], [r for r in rules if r["group"] in held]


def main() -> None:
    rng = random.Random(7)
    EVAL_OUT.mkdir(parents=True, exist_ok=True)
    seen: dict[str, int] = {}
    for rule in split(load_rules())[1]:
        n = seen[rule["alert"]] = seen.get(rule["alert"], 0) + 1
        path = EVAL_OUT / f"{rule['alert']}{f'-{n}' if n > 1 else ''}.json"
        path.write_text(json.dumps({"fault": "unknown", "alert": to_alert(rule, rng)}, indent=2) + "\n",
                        encoding="utf-8", newline="\n")
        print(path)


if __name__ == "__main__":
    main()
