import json
import random
import re
from pathlib import Path

from copilot.models import Alert
from finetune.unknown_alerts import load_rules, split, to_alert

RULES = Path(__file__).parent.parent / "finetune" / "data" / "upstream_rules.json"


def test_to_alert_fills_templates():
    for rule in load_rules(RULES):
        a = to_alert(rule, random.Random(1))
        Alert(**a)
        text = json.dumps(a)
        assert "{{" not in text and "}}" not in text and "$labels" not in text
        assert a["alertname"] == a["labels"]["alertname"] == rule["alert"]
        assert a["namespace"] == a["labels"]["namespace"]
        if re.search(r"\$labels\.pod\b", json.dumps(rule["annotations"])):
            assert a["pod"] and a["pod"] in json.dumps(a["annotations"])
    assert to_alert(rule, random.Random(1)) == to_alert(rule, random.Random(1))


def test_split_is_by_group_and_disjoint():
    rules = load_rules(RULES)
    train, held = split(rules)
    assert train and held and len(train) + len(held) == len(rules)
    assert not {r["alert"] for r in train} & {r["alert"] for r in held}
    assert not {r["group"] for r in train} & {r["group"] for r in held}
    groups = sorted({r["group"] for r in rules})
    assert {r["group"] for r in held} == {g for i, g in enumerate(groups) if i % 3 == 2}
    assert split(list(reversed(rules))) == split(rules)
