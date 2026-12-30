from moodison import sweep
from moodison.checks import REGISTRY
from moodison.db import one, rows


def test_registry_has_all_checks():
    expected = {"spend-pace", "zero-delivery", "status-flip", "cpc-blowout", "cpc-drift", "frequency", "budget-limited",
                "search-term-waste", "keyword-waste", "negative-conflict", "off-brand", "term-cpc-outlier", "geo-leak",
                "contribution-guard", "exposure-guard", "bayes-kill", "bayes-scale", "cpc-affordability", "refund-spike",
                "partner-code-collision", "data-freshness", "funnel-step-drop", "click-to-lp-loss",
                "purchase-reconciliation", "tracking-break"}
    assert expected <= set(REGISTRY)


def test_demo_sweep_finds_the_planted_problems(demo):
    r = sweep.sweep(demo)
    assert r["error"] is None and r["unknown"] == []
    ids = {f["check_id"] for f in rows(demo, "select check_id from findings")}
    for c in ("spend-pace", "exposure-guard", "bayes-kill", "bayes-scale", "search-term-waste", "geo-leak",
              "partner-code-collision", "purchase-reconciliation"):
        assert c in ids, c
    # automation is off by default: changes are staged, never applied
    assert r["applied"] == 0 and r["staged"] >= 1


def test_critical_financial_findings_skip_hysteresis(demo):
    sweep.sweep(demo)
    f = one(demo, "select status, hits from findings where check_id='exposure-guard' and severity='critical'")
    assert f["status"] == "open" and f["hits"] == 1
    w = one(demo, "select status from findings where check_id='off-brand'")
    assert w["status"] == "pending"   # a warning needs two sweeps in a row


def test_stale_feed_makes_checks_unknown_and_resolves_nothing(demo):
    sweep.sweep(demo)
    sweep.sweep(demo)
    open_before = one(demo, "select count(*) n from findings where status='open'")["n"]
    demo.execute("update feeds set last_ok='2026-12-01T00:00:00Z' where name in ('spend', 'orders')")
    demo.execute("delete from daily_metrics")   # the data vanished too: nothing may look healthy
    r = sweep.sweep(demo)
    assert "bayes-kill" in r["unknown"]
    assert r["resolved"] == 0
    assert one(demo, "select count(*) n from findings where status='open'")["n"] >= open_before - 0
    assert any(f["check_id"] == "data-freshness" for f in rows(demo, "select check_id from findings where status='open'"))
