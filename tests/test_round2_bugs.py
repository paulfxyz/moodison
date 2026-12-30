"""Regression tests for the bugs found in the second audit (docs/audit-round-2.md). One test per bug."""
import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from moodison import cells, clock, facts, freshness, ledger, llm, safety, sweep
from moodison.adapters import sync as adapter_sync
from moodison.adapters import webhook
from moodison.adapters.base import CampaignState, ChangeResult
from moodison.adapters.demo import DemoAdapter
from moodison.adapters.zernio import ZernioAdapter
from moodison.checks.base import Ctx
from moodison.checks.money import sibling_cut
from moodison.config import load, save
from moodison.db import one, rows
from moodison.ledger import OrderEvent


# 1. a malformed order row must never stop the sweep; record() validates
@pytest.mark.parametrize("bad", [dict(ts="yesterday"), dict(gross=float("nan")), dict(gross=-5), dict(qty=0),
                                 dict(currency="dollars"), dict(currency="EUR")])
def test_record_rejects_malformed_events(con, bad):
    with pytest.raises(ValueError):
        ledger.record(con, OrderEvent(order_id="X1", **{"gross": 10.0, **bad}))


def test_purchase_ref_forced_and_partial_refund_needs_ref(con):
    assert ledger.record(con, OrderEvent(order_id="P1", gross=20, ref="retry-1"))
    assert not ledger.record(con, OrderEvent(order_id="P1", gross=20, ref="retry-2"))   # a retry cannot add a second purchase
    with pytest.raises(ValueError):
        ledger.record(con, OrderEvent(order_id="P1", event_type="partial_refund", amount=5))


def test_sweep_survives_a_legacy_bad_row(demo):
    demo.execute("drop trigger order_events_no_update")
    demo.execute("insert into order_events(order_id, event_type, ref, ts, gross) values('BAD', 'purchase', '', 'not-a-date', 1)")
    r = sweep.sweep(demo)
    assert "bayes-kill" not in r["unknown"]


def test_cost_and_rate_snapshotted_at_purchase(demo):
    ledger.record(demo, OrderEvent(order_id="S1", sku="JP-GRP", gross=40, cell="A03"))
    before = ledger.order_economics(demo, "S1")["cogs"]
    demo.execute("update sku_costs set unit_cost=unit_cost*3 where sku='JP-PK'")
    assert ledger.order_economics(demo, "S1")["cogs"] == before


def test_foreign_currency_needs_a_rate_and_is_converted(demo):
    with pytest.raises(ValueError):
        ledger.record(demo, OrderEvent(order_id="E1", gross=10, currency="EUR"))
    demo.execute("insert into fx_rates values('2026-01-01', 'EUR', 1.1)")
    ledger.record(demo, OrderEvent(order_id="E1", gross=10, currency="EUR"))
    assert ledger.order_economics(demo, "E1")["gross"] == 11.0


# 2. staging dedupes on (campaign, action, kind, params); safety supersedes performance
def test_safety_change_supersedes_a_staged_scale(demo):
    ad = DemoAdapter(demo)
    up = safety.propose(demo, ad, action="set_budget", campaign_id="mi-A06", reason="scale", params={"daily_budget": 5.0})
    assert up["status"] == "staged"
    cut = safety.propose(demo, ad, action="set_budget", campaign_id="mi-A06", reason="cut", params={"daily_budget": 2.0}, kind="safety")
    assert cut["status"] == "staged" and cut["id"] != up["id"]
    assert one(demo, "select status from proposals where id=?", (up["id"],))["status"] == "superseded"
    blocked = safety.propose(demo, ad, action="set_budget", campaign_id="mi-A06", reason="again", params={"daily_budget": 4.5})
    assert "blocked" in blocked


# 3. the kill switch is read again right before an automated change
def test_kill_switch_reloaded_before_auto_approve(demo):
    ad = DemoAdapter(demo)
    save(demo, {"automation": {"enabled": True, "per_check": {"bayes-kill": True}}})
    s = load(demo)
    p = safety.propose(demo, ad, action="pause", campaign_id="me-A03", reason="t", check_id="bayes-kill", s=s)
    safety.set_kill_switch(demo, True, "alex")            # engaged after the sweep loaded its settings
    r = safety.approve(demo, p["id"], "auto", ad, auto=True, s=s)
    assert r["status"] == "staged" and "kill switch" in r["result"]


# 4. sync restates past days and keeps lost_is_* columns
class FakeNet(DemoAdapter):
    name = "fake"

    def __init__(self, con, spend_by_day):
        super().__init__(con)
        self.spend_by_day = spend_by_day

    def read_campaigns(self, a, b):
        return [CampaignState(id="go-A01", platform="google", name="NR_google_W1_A01_canada", status="active", daily_budget=11.0,
                              spend=self.spend_by_day.get(a, 0.0) if a == b else 1.0)]


def test_sync_restates_yesterday_and_keeps_lost_is(demo):
    s = load(demo)
    y = clock.add_days(clock.today(s["general"]["timezone"]), -1)
    demo.execute("update daily_metrics set lost_is_budget=0.4 where campaign_id='go-A01' and date=?", (y,))
    adapter_sync(demo, FakeNet(demo, {y: 99.0}), s)
    r = one(demo, "select spend, lost_is_budget from daily_metrics where campaign_id='go-A01' and date=?", (y,))
    assert r["spend"] == 99.0 and r["lost_is_budget"] == 0.4


# 5. zernio pagination: no 5,000-campaign ceiling; incomplete reads raise
def _zernio(pages):
    def handler(req):
        cur = req.url.params.get("cursor") or "0"
        return httpx.Response(200, json=pages[cur])
    return ZernioAdapter(key="k", client=httpx.Client(transport=httpx.MockTransport(handler), base_url="https://x"))


def test_zernio_reads_past_fifty_pages():
    pages = {str(i): {"data": [{"id": f"c{i}", "platform": "google"}],
                      "pagination": {"hasMore": i < 79, "nextCursor": str(i + 1)}} for i in range(80)}
    assert len(_zernio(pages).read_campaigns("2026-12-30", "2026-12-30")) == 80


def test_zernio_cursor_loop_raises():
    pages = {"0": {"data": [], "pagination": {"hasMore": True, "nextCursor": "1"}},
             "1": {"data": [], "pagination": {"hasMore": True, "nextCursor": "1"}}}
    with pytest.raises(RuntimeError):
        _zernio(pages).read_campaigns("2026-12-30", "2026-12-30")


# 6. the exposure cut scales every sibling and never raises a budget
def test_sibling_cut_shares_headroom_and_never_raises():
    e = {"cap": 18.0, "spent": 6.0, "lag": 1.0}
    members = {"a": {"daily_budget": 10.0, "spent": 4.0, "lag": 0.5, "possible": 15.5, "od": 2.0},
               "b": {"daily_budget": 4.0, "spent": 2.0, "lag": 0.5, "possible": 5.5, "od": 2.0},
               "c": {"daily_budget": 1.0, "spent": 0.0, "lag": 0.0, "possible": 0.0, "od": 2.0}}
    cuts = sibling_cut(e, members, 1.0)
    worst = sum(m["spent"] + m["lag"] for m in members.values()) + sum(
        (cuts.get(k, {}).get("daily_budget", m["daily_budget"]) * m["od"] - m["spent"] - m["lag"]) if cuts.get(k, {}).get("action") != "pause" else 0
        for k, m in members.items() if m["possible"] > 0)
    assert worst <= e["cap"] + 0.05
    assert all(c.get("daily_budget", 0) <= members[k]["daily_budget"] for k, c in cuts.items())


# 7. two approvals cannot spend the same headroom; resume counts od x budget
def test_reservations_block_a_second_increase(demo):
    ad = DemoAdapter(demo)
    # cell-day:A06 has 8.00 of 14.00 at risk; raising 4 -> 6 reserves 2 x 2.0 = 4.00 of the 6.00 room
    a = safety.propose(demo, ad, action="set_budget", campaign_id="mi-A06", reason="a", params={"daily_budget": 6.0})
    ad.verify = lambda cid, exp: False         # the change cannot be confirmed: the reservation must stay
    assert safety.approve(demo, a["id"], "alex", ad)["status"] == "unverified"
    assert one(demo, "select amount from budget_reservations where proposal_id=?", (a["id"],))["amount"] == pytest.approx(4.0)
    lvl = safety.exposure(demo)["levels"]["cell-day:A06"]
    assert lvl["reserved"] == pytest.approx(4.0)
    # the network row still shows 4.00 (unverified) but the second raise sees the reservation and is refused
    demo.execute("update campaigns set daily_budget=4 where id='mi-A06'")
    b = safety.propose(demo, ad, action="set_budget", campaign_id="mi-A06", reason="b", params={"daily_budget": 6.5})
    assert "blocked" in b


def test_resume_needs_cap_room(demo):
    ad = DemoAdapter(demo)
    demo.execute("update campaigns set status='paused' where id='go-A04'")
    demo.execute("update windows set cash_cap=1")
    r = safety.propose(demo, ad, action="resume", campaign_id="go-A04", reason="back")
    assert "blocked" in r


# 8. fail closed: no window or an unmapped campaign blocks increases
def test_increase_blocked_without_window_or_cell(demo):
    assert safety.budget_violations(demo, "go-A01", 3.0) == []          # cuts always allowed
    demo.execute("delete from windows")
    assert any("no active cash window" in v for v in safety.budget_violations(demo, "go-A01", 12.0))
    demo.execute("update campaigns set cell=null where id='go-A04'")
    assert any("not mapped" in v for v in safety.budget_violations(demo, "go-A04", 7.0))


def test_automation_never_raises_or_resumes(demo):
    save(demo, {"automation": {"enabled": True, "per_check": {"bayes-kill": True}}})
    assert safety.automation_allowed(load(demo), "bayes-kill", increase=True)[0] is False


# 9. dismissals expire, reopen on escalation, and cap findings cannot be dismissed
def test_dismissal_is_a_snooze_and_cap_findings_refuse(demo):
    from moodison.api import app
    sweep.sweep(demo)
    c = TestClient(app)
    cap = one(demo, "select id from findings where check_id='exposure-guard' limit 1")
    assert c.post(f"/api/findings/{cap['id']}/dismiss").status_code == 409
    f = one(demo, "select id, key from findings where check_id not in ('exposure-guard','data-freshness') limit 1")
    assert c.post(f"/api/findings/{f['id']}/dismiss").status_code == 200
    sweep.sweep(demo)
    assert one(demo, "select status from findings where id=?", (f["id"],))["status"] == "dismissed"
    demo.execute("update findings set dismissed_until='2026-12-30T00:00:00Z' where id=?", (f["id"],))   # 24 hours passed
    sweep.sweep(demo)
    assert one(demo, "select status from findings where key=?", (f["key"],))["status"] in ("open", "pending")


def test_finding_upsert_keeps_id_and_label(demo):
    sweep.sweep(demo)
    f = one(demo, "select id, key from findings where status='pending' limit 1")
    demo.execute("update findings set label='true', status='dropped' where id=?", (f["id"],))
    sweep.sweep(demo)
    g = one(demo, "select id, label from findings where key=?", (f["key"],))
    assert g["id"] == f["id"] and g["label"] == "true"


# 10. kill and scale count ad sales only
def test_partner_orders_do_not_rescue_an_ad_cell(demo):
    s = load(demo)
    for i in range(6):
        ledger.record(demo, OrderEvent(order_id=f"PT{i}", gross=40, sku="JP-GRP", cell="A03", coupon="TRAILMUMS"))
    n = Ctx(demo, s).cell_numbers("A03")
    assert n["sales"] >= 6 and n["ads_sales"] == n["sales"] - 6
    assert Ctx(demo, s).decide("A03")["decision"] in ("kill", "budget_exhausted")


# 11. cell parsing: W10 is a window, factory names and the map win
@pytest.mark.parametrize("name,cell", [("NR_google_W10_A01_canada", "A01"), ("NR_meta_W3_JP0042_group", "JP0042"),
                                       ("MO|g|ca4|CA|holidays|fam|en|value|v1|cab12", "cab12"), ("Brand_W10_x", None)])
def test_cell_from_name(name, cell):
    assert cells.cell_from_name(name) == cell


def test_campaign_map_wins(demo):
    demo.execute("insert into campaign_map values('go-A01', 'Z99', 'factory', '')")
    assert cells.resolve(demo, "go-A01", "NR_google_W1_A01_x") == "Z99"


# 12. a cut is allowed even above the cell's daily cap
def test_cut_above_daily_cap_is_allowed(demo):
    demo.execute("update campaigns set daily_budget=40 where id='go-A01'")
    assert safety.budget_violations(demo, "go-A01", 30.0) == []


# 13. budget changes on another currency are blocked
def test_foreign_currency_budget_blocked(demo):
    demo.execute("update campaigns set currency='EUR' where id='go-A04'")
    assert any("currency" in v for v in safety.budget_violations(demo, "go-A04", 7.0))


# 14. emergency stop pauses blank statuses and verifies with one listing
def test_emergency_stop_blank_status(demo):
    demo.execute("update campaigns set status='' where id='go-A04'")
    ad = DemoAdapter(demo)
    n = {"reads": 0}
    orig = ad.read_campaigns

    def counting(a, b):
        n["reads"] += 1
        return orig(a, b)
    ad.read_campaigns = counting
    r = safety.emergency_stop(demo, ad, "alex", confirm=True)
    assert one(demo, "select status from campaigns where id='go-A04'")["status"] == "paused"
    assert not r["failed"] and n["reads"] <= 2


# 15. a timeout is 'unknown', then the reconciler settles it
class TimeoutNet(DemoAdapter):
    def set_budget(self, cid, b, key):
        super().set_budget(cid, b, key)            # the change lands...
        raise httpx.ReadTimeout("slow")           # ...but the answer never arrives


def test_timeout_is_unknown_then_reconciled(demo):
    ad = TimeoutNet(demo)
    p = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="cut", params={"daily_budget": 5.0}, kind="safety")
    assert safety.approve(demo, p["id"], "alex", ad)["status"] == "unknown"
    import datetime as dt
    clock.freeze(clock.now() + dt.timedelta(minutes=5))
    assert safety.reconcile(demo, ad)["applied"] == 1
    assert one(demo, "select status from proposals where id=?", (p["id"],))["status"] == "applied"


# 16. auth: roles, actor from token, MCP approval off by default
def test_roles_and_actor(demo, monkeypatch):
    from moodison.api import app
    monkeypatch.setenv("MOODISON_API_TOKENS", "ana:viewer:viewer-token-123456,alex:approver:approver-token-1234")
    c = TestClient(app)
    v = {"Authorization": "Bearer viewer-token-123456"}
    a = {"Authorization": "Bearer approver-token-1234", "X-Moodison-Actor": "someone-else"}
    assert c.get("/api/overview", headers=v).status_code == 200
    assert c.post("/api/switches/kill", json={"on": True}, headers=v).status_code == 403
    assert c.post("/api/switches/kill", json={"on": True}, headers=a).status_code == 200
    last = rows(demo, "select actor from audit_log order by seq desc limit 1")[0]
    assert last["actor"] == "alex"


def test_mcp_cannot_approve_by_default(demo):
    from moodison.mcp import handle
    r = handle(demo, {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "approve", "arguments": {"id": 1}}},
               "agent", can_approve=True)
    assert r["error"]["code"] == -32001


def test_serve_refuses_public_host_without_token(monkeypatch):
    from moodison import cli
    monkeypatch.delenv("MOODISON_API_TOKEN", raising=False)
    monkeypatch.delenv("MOODISON_API_TOKENS", raising=False)
    with pytest.raises(SystemExit):
        cli.main(["serve", "--host", "0.0.0.0"])


# 17. a malformed webhook does not mark the orders feed fresh
def test_bad_webhook_keeps_feed_stale(con):
    with pytest.raises(ValueError):
        webhook.handle(con, {"type": "purchase", "order_id": "W", "gross": "lots"})
    assert "orders" not in freshness.status(con, load(con))


# 18 + GPT: unknown networks get 2x overdelivery
def test_overdelivery_defaults():
    s = load.__wrapped__() if hasattr(load, "__wrapped__") else None
    from moodison.config import DEFAULTS
    assert safety.overdelivery("tiktok", DEFAULTS) == 2.0 and safety.overdelivery("meta", DEFAULTS) == 1.75
    assert safety.overdelivery("newnet", DEFAULTS) == 2.0


# GPT: summary keeps unmapped spend
def test_summary_includes_unattributed_spend(demo):
    total = one(demo, "select sum(spend) s from daily_metrics")["s"]
    demo.execute("update daily_metrics set cell=null where campaign_id='go-A01'")
    sm = ledger.summary(demo)
    assert sm["spend"] == pytest.approx(total, abs=0.01) and sm["unattributed_spend"] > 0


# GPT + Gemini: flat fees are dated, not repeated in every period
def test_flat_fee_counted_once(demo):
    assert ledger.summary(demo)["flat_fees"] == 120
    assert ledger.summary(demo, since="2027-06-01", until="2027-06-30")["flat_fees"] == 0


# GPT: a failed sync makes the feed stale
def test_failed_sync_is_not_fresh(con):
    freshness.mark(con, "spend", "api")
    freshness.mark(con, "spend", "api", ok=False, error="boom")
    assert not freshness.status(con, load(con))["spend"]["fresh"]


# GPT: the dashboard and the checks share one decision
def test_dashboard_scale_uses_the_profit_gate(demo):
    from moodison.decisions import cell_decisions
    s = load(demo)
    ctx = Ctx(demo, s)
    for d in cell_decisions(demo, s):
        assert d["decision"] == ctx.decide(d["cell"])["decision"]


# LLM: typed numbers, reservations
def test_numbers_are_typed():
    assert not llm.numbers_preserved("Spend $5 today", "Spend 5% today")
    assert llm.numbers_preserved("CPA $12.50 on 3 sales", "3 sales at a CPA of $12.5")


def test_llm_reservation_blocks_overrun(con):
    save(con, {"llm": {"daily_budget_usd": 0.01}})
    assert llm.reserve(con, "t", 0.008, 0.01)
    assert llm.reserve(con, "t", 0.008, 0.01) is None


# facts: the incremental path equals a rebuild
def test_incremental_facts_equal_rebuild(demo):
    facts.refresh(demo)
    ledger.record(demo, OrderEvent(order_id="INC1", gross=50, sku="JP-GRP", cell="A03", click_id="x", utm_source="meta"))
    demo.execute("update daily_metrics set spend=spend+1 where campaign_id='go-A01'")
    facts.refresh(demo)
    inc = rows(demo, "select * from cell_day order by cell, date")
    inc_o = rows(demo, "select order_id, contribution from order_facts order by order_id")
    facts.rebuild(demo)
    assert inc == rows(demo, "select * from cell_day order by cell, date")
    assert inc_o == rows(demo, "select order_id, contribution from order_facts order by order_id")


def test_paused_campaign_keeps_unreported_lag(demo):
    """GPT-6.3: pausing must not erase spend made before the pause that the network has not reported yet."""
    from moodison import safety
    before = safety.exposure(demo)["campaigns"]["mi-A02"]
    assert before["spent"] > 0 and before["lag"] > 0
    demo.execute("update campaigns set status='paused' where id='mi-A02'")
    demo.execute("update snapshots set status='paused' where campaign_id='mi-A02'")
    after = safety.exposure(demo)["campaigns"]["mi-A02"]
    assert after["possible"] == 0 and after["lag"] > 0
