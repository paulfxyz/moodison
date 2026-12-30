import datetime as dt

import pytest

from moodison import clock, safety, sweep
from moodison.adapters.base import NotSupported
from moodison.adapters.demo import DemoAdapter
from moodison.config import save


def _stage(con, ad, cid="go-A03", kind="performance"):
    return safety.propose(con, ad, action="pause", campaign_id=cid, reason="test", check_id="bayes-kill", kind=kind)


def test_approve_executes_once_and_verifies(demo):
    ad = DemoAdapter(demo)
    p = _stage(demo, ad, "me-A03")
    r = safety.approve(demo, p["id"], "alex", ad)
    assert r["status"] == "applied"
    assert safety.approve(demo, p["id"], "alex", ad)["result"] == "not staged"   # second click does nothing
    assert len([c for c in ad.calls if c[0] == "pause"]) == 1


def test_duplicate_stage_returns_the_open_proposal(demo):
    ad = DemoAdapter(demo)
    assert _stage(demo, ad, "me-A03")["id"] == _stage(demo, ad, "me-A03")["id"]


def test_proposals_expire(demo):
    ad = DemoAdapter(demo)
    p = _stage(demo, ad, "me-A03")
    clock.freeze(clock.now() + dt.timedelta(minutes=31))
    assert safety.approve(demo, p["id"], "alex", ad)["status"] == "expired"
    assert ad.calls == []


def test_stale_data_refuses_performance_changes(demo):
    ad = DemoAdapter(demo)
    p = _stage(demo, ad, "me-A03")
    demo.execute("update feeds set last_ok='2026-12-20T00:00:00Z' where name='spend'")
    r = safety.approve(demo, p["id"], "alex", ad)
    assert r["status"] == "staged" and "stale" in r["result"]
    assert ad.calls == []


def test_campaign_changed_since_proposal_is_stale(demo):
    ad = DemoAdapter(demo)
    p = _stage(demo, ad, "me-A03")
    demo.execute("update campaigns set daily_budget=daily_budget+1 where id='me-A03'")
    assert safety.approve(demo, p["id"], "alex", ad)["status"] == "stale"


def test_budget_increase_over_cap_is_blocked(demo):
    ad = DemoAdapter(demo)
    r = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="scale", params={"daily_budget": 500})
    assert "blocked" in r
    # a cut is always allowed
    r = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="cut", params={"daily_budget": 2}, kind="safety")
    assert r["status"] == "staged"


def test_not_supported_becomes_manual(demo):
    class ReadOnly(DemoAdapter):
        def pause(self, campaign_id, key):
            raise NotSupported("read-only adapter")
    ad = ReadOnly(demo)
    p = _stage(demo, ad, "me-A03")
    r = safety.approve(demo, p["id"], "alex", ad)
    assert r["status"] == "approved" and r["result"].startswith("manual")


def test_kill_switch_blocks_automation(demo):
    save(demo, {"automation": {"enabled": True, "per_check": {"bayes-kill": True}}})
    s = __import__("moodison.config", fromlist=["load"]).load(demo)
    assert safety.automation_allowed(s, "bayes-kill")[0]
    safety.set_kill_switch(demo, True, "alex")
    s = __import__("moodison.config", fromlist=["load"]).load(demo)
    assert safety.automation_allowed(s, "bayes-kill") == (False, "kill switch engaged")


def test_emergency_stop_needs_confirmation(demo):
    ad = DemoAdapter(demo)
    assert "error" in safety.emergency_stop(demo, ad, "alex")
    assert ad.calls == []
    r = safety.emergency_stop(demo, ad, "alex", confirm=True)
    assert r["paused"] >= 5
    assert demo.execute("select count(*) from campaigns where status='active'").fetchone()[0] == 0


def test_audit_chain_detects_tampering(demo):
    sweep.sweep(demo)
    assert safety.verify_chain(demo)["ok"]
    demo.execute("drop trigger audit_no_update")
    demo.execute("update audit_log set data='{}' where seq=1")
    v = safety.verify_chain(demo)
    assert not v["ok"] and v["broken_at"] == 1


def test_audit_log_is_append_only(demo):
    safety.audit(demo, "t", "x")
    with pytest.raises(Exception):
        demo.execute("delete from audit_log")


def test_exposure_counts_lag_and_possible_spend(demo):
    e = safety.exposure(demo)["levels"]
    a04 = e["cell-day:A04"]
    assert a04["exposure"] >= a04["spent"]
    assert a04["share"] > 1
