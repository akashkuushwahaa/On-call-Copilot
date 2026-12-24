from unittest.mock import MagicMock

from copilot.llm import CATEGORY_DEFINITIONS, diagnose, triage
from copilot.models import Alert, Evidence, Triage
from copilot.verify import ALLOWED_ACTIONS


def test_alert_is_redacted_before_both_llm_calls():
    alert = Alert(fingerprint="f", alertname="A", namespace="demo", pod="p", labels={},
                  annotations={"description": "password=hunter2"}, starts_at="t")
    llm = MagicMock()
    triage(alert, llm)
    diagnose(alert, Triage(category="unknown", confidence=0.0), Evidence(items=[]), llm)
    calls = llm.with_structured_output.return_value.invoke.call_args_list
    assert len(calls) == 2
    for call in calls:
        sent = call.args[0][1].content
        assert "password=[REDACTED]" in sent and "hunter2" not in sent


def test_every_category_has_a_definition():
    assert set(CATEGORY_DEFINITIONS) | {"unknown"} == set(ALLOWED_ACTIONS)


def test_diagnose_prompt_carries_definitions():
    alert = Alert(fingerprint="f", alertname="A", namespace="demo", pod="p", labels={}, annotations={}, starts_at="t")
    llm = MagicMock()
    diagnose(alert, Triage(category="unknown", confidence=0.0), Evidence(items=[]), llm)
    system = llm.with_structured_output.return_value.invoke.call_args.args[0][0].content
    for cat, definition in CATEGORY_DEFINITIONS.items():
        assert f"  {cat}: {definition} → allowed: " in system
    assert "  unknown: none" in system
