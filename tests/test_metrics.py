from eval.catalog import FAULTS
from eval.metrics import percentile, render_report, score

A = {"pod": "orders-1-x", "starts_at": "2026-01-01T00:00:00Z"}
EVD = {"items": [{"source": "logs", "text": "Error: DATABASE_URL is not set"}]}


def rec(fault="bad_deploy_crash", cat="bad_deploy_crash", action="rollback", target="orders", **kw):
    r = {"fault": fault, "run": 1, "injected_at": 1767225600.0, "alert": A, "triage": None, "evidence": EVD,
         "diagnosis_raw": {"category": cat, "quotes": ["Error: DATABASE_URL is not set"], "action": action, "target": target},
         "diagnosis": {"category": cat, "quotes": [], "action": action, "target": target},
         "verified": True, "status": "diagnosed", "outcome": None, "diagnosed_at": 1767225610.0, "cost_usd": None, "extras": []}
    return r | kw


def test_catalog_matches_spec():
    assert len(FAULTS) == 10
    assert FAULTS["slow_dependency"].action == FAULTS["disk_pressure"].action == "none"
    assert FAULTS["dependency_down"].target == "inventory"
    assert FAULTS["oom"].target == "alert.pod"


def test_score_counts_missing_and_failed_as_wrong():
    m = score([rec(), rec(status="failed", diagnosis=None, diagnosis_raw=None), rec(alert=None)])
    assert m["category_accuracy"] == 1 / 3 and m["failures"] == 2 and m["n"] == 3


def test_evidence_precision_uses_raw_quotes():
    r = rec()
    r["diagnosis_raw"]["quotes"] = ["a real line here", "invented line xx"]
    r["evidence"] = {"items": [{"source": "s", "text": "x a  real line here y"}]}
    assert score([r])["evidence_precision"] == 0.5


def test_action_accuracy_checks_target():
    assert score([rec(target="inventory")])["action_accuracy"] == 0
    assert score([rec()])["action_accuracy"] == 1
    oom = rec("oom", "oom", "restart", "orders-1-x")
    assert score([oom])["action_accuracy"] == 1
    none = rec("slow_dependency", "slow_dependency", "none", None)
    assert score([none])["action_accuracy"] == 1


def test_fix_resolution_only_counts_executed():
    assert score([rec()])["fix_resolution_rate"] is None
    m = score([rec(outcome="resolved"), rec(outcome="still_firing"), rec(outcome="action_failed"), rec(outcome="rejected")])
    assert m["fix_resolution_rate"] == 1 / 3


def test_percentiles():
    xs = list(range(1, 21))
    assert percentile(xs, 50) == 10 and percentile(xs, 95) == 19
    assert percentile([], 50) is None


def test_ttd_and_none_tolerance():
    m = score([rec(), rec(diagnosed_at=None, injected_at=None, outcome=None)])
    assert m["ttd_p50_s"] == 10 and m["e2e_p50_s"] == 10
    assert score([])["n"] == 0


def test_render_report_has_headline_table():
    rs = [rec(), rec("oom", "oom", "restart", "orders-1-x")]
    out = render_report(score(rs), rs, {"env": "kind", "model": "m", "date": "d", "runs": 1})
    assert "| category_accuracy |" in out and "| oom |" in out and "| bad_deploy_crash |" in out


def test_evidence_precision_ignores_source_tag():
    r = rec()
    r["diagnosis_raw"]["quotes"] = ["[logs/orders-1] Error: DATABASE_URL is not set"]
    assert score([r])["evidence_precision"] == 1


def test_provider_failures_are_counted_and_still_wrong():
    rs = [rec(), *(rec(status="failed", diagnosis=None, error=e)
                   for e in ("503 x", "UNAVAILABLE", "429", "RESOURCE_EXHAUSTED", "KeyError"))]
    m = score(rs)
    assert m["provider_failures"] == 4 and m["n"] == 6 and m["category_accuracy"] == 1 / 6
    assert "| provider_failures | 4 |" in render_report(m, rs, {})


def test_triage_fallbacks_are_counted():
    rs = [rec(triage={"category": "unknown", "confidence": 0.0}), rec(triage={"category": "unknown", "confidence": 0.4}), rec()]
    m = score(rs)
    assert m["triage_fallbacks"] == 1
    assert "| triage_fallbacks | 1 |" in render_report(m, rs, {})
