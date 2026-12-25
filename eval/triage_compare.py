"""Compare triage models on the held-out eval alerts (spec §8.4) and decide whether the fine-tuned one ships.
Usage: python -m eval.triage_compare --models ft=ollama:oncall-triage:0.6b,big=google_genai:gemini-3.5-flash-lite,\\
base=ollama:qwen3:0.6b,ft1.7=ollama:oncall-triage:1.7b [--out DIR] [--alerts eval/unknown_alerts]
ft and big decide the ship line; other labels are context rows. Re-run with the same --out to resume: rows
already answered are reused, errored and not-run ones retried."""
import argparse
import json
import platform
import re
import statistics
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from langchain_core.exceptions import OutputParserException
from pydantic import ValidationError

from copilot.llm import triage
from copilot.main import make_llm
from copilot.models import Alert
from eval.live import ROOT, Clock, _iso

# The model answered, but badly: a miss. Any other exception is a provider/transport error.
BAD_OUTPUT = (OutputParserException, ValidationError)

NOTES = [
    "## Notes",
    "",
    ("- Demo alert text is templated: 360 of the 600 demo-fault training examples (660 with the unknown class) match an eval alert except pod name, fingerprint, "
     "time and measured values. The held-out score measures recognition of known demo alert templates, not "
     "generalisation to unseen alerts."),
    ("- This is the triage step only, from the alert alone. Gemini still does diagnosis. Triage accuracy is not the "
     "end-to-end category accuracy in `eval/REPORT.md`."),
    ("- The base `qwen3:0.6b` row ran with Ollama's default thinking behaviour. The copilot sends no think flag, "
     "because `think:false` made Ollama alter the fine-tune's prompt."),
    ("- Latency: the procedure is a laptop with Ollama run with OLLAMA_VULKAN=0 (CPU); this script does not check "
     "that. The first call per Ollama model includes model load. Gemini latencies include any client retry backoff."),
    ("- Cost per 1k alerts: $0 billed for both the local CPU model and the Gemini free tier; no paid-tier price was "
     "computed."),
    ("- If the triage model fails, answers unknown, or is below 0.5 confidence, the graph asks the big model "
     "instead (spec §7.2) and logs which model triaged. The fine-tune answers 0.9 for every demo class it answers (unknown is 0.0), so in practice "
     "its unknown answer is what hands an alert to the big model."),
    ("- Unknown set (`--alerts eval/unknown_alerts`): kube-prometheus-stack rule groups held out from training. "
     "Synthetic upstream alerts differ from demo alerts on the surface (runbook_url, labels), so this measures "
     "\"not a demo alert\" more than understanding. 4 of 51 held-out rules are near-templates of training rules."),
    ("- `triage_fallbacks` (in eval metrics) now means both triage models failed (or the only one, when triage and "
     "diagnosis share a model). It is a proxy: a genuine unknown/0.0 answer would also count."),
]


class _Recorder:
    """triage() swallows exceptions; keep them so a provider failure isn't scored as a model miss."""

    def __init__(self, llm):
        self.llm, self.error, self.schema = llm, None, None

    def with_structured_output(self, schema):
        self.schema = schema
        return self

    def invoke(self, msgs):
        try:
            return self.llm.with_structured_output(self.schema).invoke(msgs)
        except Exception as e:
            self.error = e
            raise


def load_alerts(rec_dir: Path = ROOT / "eval" / "recordings") -> list[tuple[dict, str]]:
    recs = ((f.name, json.loads(f.read_text(encoding="utf-8"))) for f in sorted(rec_dir.glob("*.json")))
    return [({**r["alert"], "file": name}, r["fault"]) for name, r in recs if r["alert"]]


def compare(models: dict[str, Any], alerts: list[tuple[dict, str]], clock=time.perf_counter, on_row=None,
            done: dict | None = None) -> dict:
    """done maps (label, alert file) to an earlier error-free row, reused without a call."""
    out = {}
    for label, llm in models.items():
        rows, quota = [], False
        for alert, fault in alerts:
            if old := (done or {}).get((label, alert.get("file"))):
                rows.append(old)
                continue
            row = {"model": label, "alert": alert.get("file"), "fault": fault, "predicted": None, "correct": None, "latency_s": None,
                   "error": "not run: quota hit (429)"}
            if not quota:
                rec = _Recorder(llm)
                start = clock()
                t = triage(Alert(**alert), rec)
                row["latency_s"] = clock() - start
                if (e := rec.error) and not isinstance(e, BAD_OUTPUT):
                    row["error"] = f"{type(e).__name__}: {str(e)[:200]}"
                    if "429" in str(e):  # as eval/live.py: stop, don't burn through the quota
                        quota = True
                        print(f"{label}: LLM quota hit ({str(e)[:200]}); skipping its remaining alerts", file=sys.stderr)
                else:
                    row.update(predicted=t.category, correct=t.category == fault, error=None)
            rows.append(row)
            if on_row:
                on_row(row)
        scored = [r for r in rows if not r["error"]]
        correct = sum(r["correct"] for r in scored)
        out[label] = {"n": len(scored), "correct": correct, "accuracy": correct / len(scored) if scored else None,
                      "p50_s": statistics.median(r["latency_s"] for r in scored) if scored else None,
                      "errors": len(rows) - len(scored), **({"stopped": "429"} if quota else {})}
    return out


def render(rows: dict) -> str:
    lines = ["| model | n | correct | accuracy | p50 latency (s) | errors | cost |",
             "|---|---|---|---|---|---|---|"]
    for label, s in rows.items():
        acc = "-" if s["accuracy"] is None else f"{s['accuracy']:.1%}"
        p50 = "-" if s["p50_s"] is None else f"{s['p50_s']:.2f}"
        n = f"{s['n']}/{s['n'] + s['errors']}" if s["errors"] else str(s["n"])
        if s.get("stopped"):
            n = f"n={n}, stopped: {s['stopped']}"
        cost = "n/a (Gemini free tier, $0 billed)" if label == "big" else "$0 (local CPU)"
        lines.append(f"| {label} | {n} | {s['correct']} | {acc} | {p50} | {s['errors']} | {cost} |")
    ft, big = rows.get("ft"), rows.get("big")
    if not (ft and big):
        verdict = "inconclusive (needs both ft and big)"
    elif ft["errors"] or big["errors"]:
        verdict = "inconclusive (provider errors)"
    elif not (ft["n"] and big["n"]):
        verdict = "inconclusive (nothing scored)"
    else:
        verdict = "yes" if ft["correct"] >= big["correct"] - 1 else "no"
    return "\n".join([*lines, "", f"Ship fine-tuned as default: {verdict}", "", *NOTES, ""])


def _ollama_version() -> str:
    try:
        text = subprocess.run(["ollama", "--version"], check=False, capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.TimeoutExpired):
        return "?"
    found = re.search(r"\d+\.\d+\.\d+", text)  # with no server running the output is warnings plus the client version
    return found.group() if found else "?"


def main(argv=None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--models", required=True, help="label=model,...: ft vs big (Gemini) decides shipping; other labels are context")
    p.add_argument("--out", help="results dir (default eval/triage/<date>); reuse it to resume")
    p.add_argument("--alerts", default="eval/recordings",
                   help="dir of {fault, alert} files (default eval/recordings; eval/unknown_alerts for the unknown set)")
    args = p.parse_args(argv)
    specs = dict(m.split("=", 1) for m in args.models.split(","))
    models = {label: make_llm(m) for label, m in specs.items()}  # fail on a bad spec before any call
    alerts = load_alerts(ROOT / args.alerts)  # relative to the repo root
    date = _iso(Clock.now())[:10]
    out = Path(args.out) if args.out else ROOT / "eval" / "triage" / date
    out.mkdir(parents=True, exist_ok=True)
    path = out / "results.jsonl"
    old = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()] if path.exists() else []
    saved = {(r["model"], r["alert"]): r for r in old}
    # a label now pointing at another model starts over
    done = {k: r for k, r in saved.items() if not r["error"] and r["spec"] == specs.get(r["model"])}

    def write(row):  # one row per (label, alert); replaced atomically so a crash loses no paid-for call
        saved[row["model"], row["alert"]] = {**row, "spec": specs[row["model"]]}
        tmp = out / "results.jsonl.tmp"
        tmp.write_text("".join(json.dumps(r) + "\n" for r in saved.values()), encoding="utf-8")
        tmp.replace(path)

    stats = compare(models, alerts, on_row=write, done=done)
    if any(s["errors"] for s in stats.values()):
        print(f"some rows are unfinished; retry them with --out {out}", file=sys.stderr)
    results = out.resolve()
    if results.is_relative_to(ROOT):
        results = results.relative_to(ROOT)
    header = [f"# Triage comparison ({date})", "",
              f"- Results: {results.as_posix()}",
              f"- Host CPU: {platform.processor() or platform.machine()}",
              f"- Ollama: {_ollama_version()}",
              *(f"- {label}: `{m}`" for label, m in specs.items()),
              f"- Alerts: {len(alerts)} from {args.alerts}",
              "", ""]
    md = "\n".join(header) + render(stats)
    if (notes := out / "notes.md").exists():  # facts about this run only
        md += notes.read_text(encoding="utf-8")
    (ROOT / "eval" / "TRIAGE.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    sys.exit(main())
