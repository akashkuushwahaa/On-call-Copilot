"""Replay eval: run the graph on recorded evidence with Kubernetes stubbed; the LLM is real;
temperature 0 is requested, but this model appears to ignore it, so replay is not deterministic.
Usage: python -m eval.replay [--recordings DIR] [--thresholds FILE]. Exit 1 gate failed / write attempted, 2 no recordings."""
import argparse
import json
import os
import sys
import uuid
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver

from copilot.graph import build_graph
from copilot.models import Alert, Evidence, Triage
from eval.metrics import render_report, score

ROOT = Path(__file__).resolve().parent.parent
GATED = ("category_accuracy", "evidence_precision", "action_accuracy")


class _Stub:
    def __init__(self, out):
        self.out = out

    def with_structured_output(self, _schema):
        return self

    def invoke(self, _msgs):
        return self.out


def replay_one(rec: dict, diagnose_llm, checkpointer) -> dict:
    out = {"fault": rec["fault"], "run": rec.get("run"), "alert": rec.get("alert"), "evidence": rec.get("evidence"),
           "triage": rec.get("triage"), "diagnosis": None, "diagnosis_raw": None, "status": "failed",
           "outcome": None, "diagnosed_at": None, "injected_at": None, "cost_usd": None, "writes": 0}
    if not (rec.get("alert") and rec.get("evidence") and rec.get("triage")):
        return out  # live run never produced an incident: scores as wrong, never dropped
    calls = []

    def sentinel(*_a):
        calls.append(1)
        return ""

    ev = Evidence(**rec["evidence"])
    g = build_graph(_Stub(Triage(**rec["triage"])), diagnose_llm, lambda _a: ev, lambda _s: None,
                    sentinel, sentinel, sentinel, checkpointer)
    cfg = {"configurable": {"thread_id": uuid.uuid4().hex}}
    try:
        s = g.invoke({"incident_id": cfg["configurable"]["thread_id"], "alert": Alert(**rec["alert"])}, cfg)
    except Exception as e:  # noqa: BLE001
        out["error"] = f"{type(e).__name__}: {e}"[:300]
        return out
    finally:
        out["writes"] = len(calls)
    d, raw = s.get("diagnosis"), s.get("diagnosis_raw")
    out.update(diagnosis=d and d.model_dump(), diagnosis_raw=raw and raw.model_dump(),
               status="awaiting_approval" if d and d.action != "none" else "diagnosed" if d else "failed")
    return out


def _llm():
    from langchain.chat_models import init_chat_model
    return init_chat_model(os.environ.get("LLM_MODEL", "google_genai:gemini-3.5-flash-lite"),
                           temperature=0, timeout=60, max_retries=5)


def main(argv=None, diagnose_llm=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--recordings", default=str(ROOT / "eval" / "recordings"))
    p.add_argument("--thresholds", default=str(ROOT / "eval" / "thresholds.json"))
    a = p.parse_args(argv)
    files = sorted(Path(a.recordings).glob("*.json"))
    if not files:
        print("no recordings", file=sys.stderr)
        return 2
    llm = diagnose_llm or _llm()
    recs = [replay_one(json.loads(f.read_text()), llm, InMemorySaver()) for f in files]
    m = score(recs)
    print(render_report(m, recs, {"env": "replay", "model": os.environ.get("LLM_MODEL", "default"), "runs": len(recs)}))
    th = json.loads(Path(a.thresholds).read_text())
    bad = [k for k in GATED if (m[k] or 0) < th[k]]
    writes = sum(r["writes"] for r in recs)
    if bad or writes:
        print(f"GATE FAILED: below threshold {bad}; writes without approval: {writes}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
