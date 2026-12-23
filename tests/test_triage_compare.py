import json

import pytest
from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from copilot.models import Triage
from eval.triage_compare import compare, load_alerts, render


class Llm:
    """Stub: answers from a list, one per call; an exception instance is raised."""

    def __init__(self, *answers):
        self.answers = list(answers)

    def with_structured_output(self, schema):
        return self

    def invoke(self, msgs):
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return Triage(category=a, confidence=0.9) if a else None


def alert(n):
    return ({"fingerprint": str(n), "alertname": "A", "namespace": "demo", "pod": None,
             "labels": {}, "annotations": {}, "starts_at": "2026-01-01T00:00:00Z"}, "oom")


ALERTS = [alert(1), alert(2), alert(3)]


def ticking():
    t = iter([0, 1, 10, 12, 20, 29] * 10)
    return lambda: next(t)


def test_compare_scores_and_latency():
    rows = []
    out = compare({"right": Llm("oom", "oom", "oom"), "wrong": Llm("bad_image", None, "oom"),
                   "raises": Llm("oom", RuntimeError("boom " + "x" * 300), "bad_image")},
                  ALERTS, clock=ticking(), on_row=rows.append)
    assert out["right"] == {"n": 3, "correct": 3, "accuracy": 1.0, "p50_s": 2, "errors": 0}
    assert (out["wrong"]["correct"], out["wrong"]["n"], out["wrong"]["errors"]) == (1, 3, 0)  # None -> unknown -> wrong
    assert (out["raises"]["n"], out["raises"]["correct"], out["raises"]["accuracy"], out["raises"]["errors"]) == (2, 1, 0.5, 1)
    bad = [r for r in rows if r["error"]]
    assert bad == [{"model": "raises", "fault": "oom", "predicted": None, "correct": None, "latency_s": 2,
                    "error": "RuntimeError: " + ("boom " + "x" * 300)[:200]}]
    assert len(rows) == 9


def test_quota_stops_that_model_only():
    rows = []
    gemini = Llm("oom", RuntimeError("429 RESOURCE_EXHAUSTED"), "oom")
    out = compare({"gemini": gemini, "ft": Llm("oom", "oom", "oom")}, ALERTS, on_row=rows.append)
    assert gemini.answers == ["oom"]  # third alert never sent
    assert out["gemini"] == {"n": 1, "correct": 1, "accuracy": 1.0, "p50_s": out["gemini"]["p50_s"], "errors": 2,
                             "stopped": "429"}
    assert [r["error"] for r in rows if r["model"] == "gemini"][2].startswith("not run")
    assert out["ft"]["correct"] == 3


def invalid_category():
    try:
        Triage(category="nope", confidence=1)
    except ValidationError as e:
        return e


@pytest.mark.parametrize("exc", [invalid_category(), OutputParserException("not json"),
                                 json.JSONDecodeError("bad", "{", 0)])
def test_bad_output_is_a_miss(exc):
    rows = []
    out = compare({"ft": Llm(exc)}, [alert(1)], on_row=rows.append)
    assert (out["ft"]["n"], out["ft"]["correct"], out["ft"]["errors"]) == (1, 0, 0)
    assert (rows[0]["predicted"], rows[0]["correct"], rows[0]["error"]) == ("unknown", False, None)


@pytest.mark.parametrize("exc", [ConnectionError("refused"), TimeoutError("60s"), RuntimeError("429 quota"),
                                 RuntimeError("503 unavailable")])
def test_provider_failure_is_an_error(exc):
    out = compare({"ft": Llm(exc)}, [alert(1)])
    assert (out["ft"]["n"], out["ft"]["errors"]) == (0, 1)


def stats(correct, errors=0, n=30):
    return {"n": n, "correct": correct, "accuracy": correct / n if n else None, "p50_s": 1.5 if n else None,
            "errors": errors}


def test_render_has_ship_line():
    ship = "Ship fine-tuned as default: "
    assert ship + "yes" in render({"ft": stats(27), "big": stats(28)})
    assert ship + "no" in render({"ft": stats(26), "big": stats(28)})
    assert ship + "inconclusive (provider errors)" in render({"ft": stats(27), "big": stats(5, errors=25, n=5)})
    assert ship + "inconclusive (provider errors)" in render({"ft": stats(29, errors=1, n=29), "big": stats(28)})
    assert "inconclusive" in render({"ft": stats(27)})
    assert "| big | 0/30 | 0 | - | - | 30 |" in render({"big": stats(0, errors=30, n=0)})


def test_gemini_failure_only_marks_its_row():
    gemini = {**stats(15, errors=12, n=18), "stopped": "429"}
    md = render({"ft": stats(27), "big": stats(28), "gemini": gemini})
    assert "Ship fine-tuned as default: yes" in md
    assert "| gemini | n=18/30, stopped: 429 |" in md


def test_cost_column():
    md = render({"ft": stats(27), "base": stats(20), "big": stats(28), "gemini": stats(28)})
    lines = {l.split("|")[1].strip(): l for l in md.splitlines() if l.startswith("|")}
    assert all("$0 (local CPU)" in lines[m] for m in ("ft", "base", "big"))
    assert "n/a (Gemini free tier, $0 billed)" in lines["gemini"]


def test_load_alerts_skips_null_alerts(tmp_path):
    a, fault = alert(1)
    (tmp_path / "a.json").write_text(json.dumps({"fault": fault, "alert": a}))
    (tmp_path / "b.json").write_text(json.dumps({"fault": "oom", "alert": None}))
    assert load_alerts(tmp_path) == [(a, "oom")]
