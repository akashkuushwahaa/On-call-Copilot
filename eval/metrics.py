import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

from copilot.verify import quote_hits
from eval.catalog import FAULTS


def percentile(xs: list[float], p: float) -> float | None:
    """Nearest-rank percentile."""
    if not xs:
        return None
    s = sorted(xs)
    return s[max(-(-p * len(s) // 100), 1) - 1]


def _ts(iso: str | None) -> float | None:
    try:
        return datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return None


def _failed(r: dict) -> bool:
    return r.get("status") == "failed" or not r.get("alert") or not r.get("diagnosis")


def _ok(r: dict) -> tuple[bool, bool]:
    """(category_ok, action_ok); a failed or incomplete record is wrong on both."""
    f = FAULTS.get(r["fault"])
    if _failed(r) or f is None:
        return False, False
    d = r["diagnosis"]
    want = r["alert"].get("pod") if f.target == "alert.pod" else f.target
    return d["category"] == f.name, d["action"] == f.action and (f.action == "none" or d.get("target") == want)


def _quote_hits(r: dict) -> tuple[int, int]:
    texts = [i["text"] for i in (r.get("evidence") or {}).get("items", [])]
    qs = (r.get("diagnosis_raw") or {}).get("quotes", [])
    return sum(quote_hits(q, texts) for q in qs), len(qs)


def score(records: list[dict]) -> dict:
    n = len(records)
    oks = [_ok(r) for r in records]
    hits = [_quote_hits(r) for r in records]
    quotes = sum(t for _, t in hits)
    executed = [r["outcome"] for r in records if r.get("outcome") in ("resolved", "still_firing", "action_failed")]
    ttd = [r["diagnosed_at"] - t for r in records
           if r.get("diagnosed_at") is not None and (t := _ts((r.get("alert") or {}).get("starts_at"))) is not None]
    e2e = [r["diagnosed_at"] - r["injected_at"] for r in records
           if r.get("diagnosed_at") is not None and r.get("injected_at") is not None]
    costs = [r["cost_usd"] for r in records if r.get("cost_usd") is not None]
    per: dict[str, dict] = {}
    for r, (c, a) in zip(records, oks):
        p = per.setdefault(r["fault"], {"category_ok": 0, "action_ok": 0, "n": 0})
        p["category_ok"] += c
        p["action_ok"] += a
        p["n"] += 1
    return {
        "n": n,
        "failures": sum(_failed(r) for r in records),
        "provider_failures": sum(
            any(s in (r.get("error") or "") for s in ("503", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED")) for r in records),
        # triage() swallows provider errors, so they show up here and not in provider_failures
        "triage_fallbacks": sum(r.get("triage") == {"category": "unknown", "confidence": 0.0} for r in records),
        "category_accuracy": sum(c for c, _ in oks) / n if n else None,
        "evidence_precision": sum(h for h, _ in hits) / quotes if quotes else None,
        "no_quote_incidents": sum(not _failed(r) and t == 0 for r, (_, t) in zip(records, hits)),
        "action_accuracy": sum(a for _, a in oks) / n if n else None,
        "fix_resolution_rate": executed.count("resolved") / len(executed) if executed else None,
        "ttd_p50_s": percentile(ttd, 50), "ttd_p95_s": percentile(ttd, 95),
        "e2e_p50_s": percentile(e2e, 50), "e2e_p95_s": percentile(e2e, 95),
        "cost_per_incident_usd": statistics.fmean(costs) if costs else None,
        "per_fault": per,
    }


def _fmt(v) -> str:
    return "n/a" if v is None else f"{v:.3f}" if isinstance(v, float) else str(v)


def render_report(metrics: dict, records: list[dict], meta: dict) -> str:
    head = " · ".join(f"{k}: {meta.get(k, '?')}" for k in ("env", "model", "date", "runs"))
    if "triage_model" in meta:
        head += f"\n\ntriage_model: {meta['triage_model']}"
    lines = [f"# Eval report\n\n{head}\n", "| metric | value |", "|---|---|"]
    lines += [f"| {k} | {_fmt(v)} |" for k, v in metrics.items() if k != "per_fault"]
    lines += ["", "| fault | n | category_ok | action_ok |", "|---|---|---|---|"]
    lines += [f"| {f} | {p['n']} | {p['category_ok']} | {p['action_ok']} |" for f, p in metrics["per_fault"].items()]
    extras = [(r["fault"], e) for r in records for e in r.get("extras") or []]
    if extras:
        lines += ["", "## Extras", *[f"- {f}: {e}" for f, e in extras]]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    d = Path(sys.argv[1])
    recs = [json.loads(x) for x in (d / "results.jsonl").read_text().splitlines() if x.strip()]
    print(render_report(score(recs), recs, json.loads((d / "meta.json").read_text())))
