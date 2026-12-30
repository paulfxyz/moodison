import pytest

from moodison import ledger
from moodison.ledger import OrderEvent


def _setup(con):
    con.execute("insert into sku_costs values('SKU', 52.0, 82.0, 'pack')")
    con.execute("insert into partners(id, name, kind, commission_pct, flat_fee, codes) values('p1','P1','partner',0.22,0,'P1CODE')")


def test_duplicate_events_are_ignored(con):
    _setup(con)
    e = OrderEvent(order_id="o1", sku="SKU", gross=82.0, ts="2026-12-30T10:00:00Z")
    assert ledger.record(con, e) is True
    assert ledger.record(con, OrderEvent(order_id="o1", sku="SKU", gross=82.0, ts="2026-12-30T10:00:00Z")) is False
    assert con.execute("select count(*) from order_events").fetchone()[0] == 1


def test_contribution_uses_sku_cost_and_fees(con):
    _setup(con)
    ledger.record(con, OrderEvent(order_id="o1", sku="SKU", gross=82.0, ts="2026-12-30T10:00:00Z"))
    o = ledger.order_economics(con, "o1")
    fees = 82.0 * 0.029 + 0.30
    assert o["cogs_source"] == "sku"
    assert o["contribution"] == pytest.approx(82.0 - 52.0 - fees, abs=0.01)


def test_fallback_margin_when_sku_unknown(con):
    _setup(con)
    ledger.record(con, OrderEvent(order_id="o2", sku="NEW", gross=100, ts="2026-12-30T10:00:00Z"))
    o = ledger.order_economics(con, "o2")
    assert o["cogs_source"] == "fallback margin"
    assert o["cogs"] == pytest.approx(64.0)


def test_refund_claws_back_commission_and_keeps_cogs(con):
    _setup(con)
    ledger.record(con, OrderEvent(order_id="o3", sku="SKU", gross=82.0, coupon="P1CODE", ts="2026-12-30T10:00:00Z"))
    before = ledger.order_economics(con, "o3")
    assert before["commission"] > 0
    ledger.record(con, OrderEvent(order_id="o3", event_type="refund", ts="2026-12-30T12:00:00Z"))
    after = ledger.order_economics(con, "o3")
    assert after["commission"] == 0 and after["net_revenue"] == 0
    assert after["cogs"] == pytest.approx(52.0)   # eSIM already issued: cost is not recovered by default
    assert after["contribution"] < 0


def test_paid_click_plus_partner_code_is_held(con):
    _setup(con)
    ledger.record(con, OrderEvent(order_id="o4", sku="SKU", gross=82.0, coupon="P1CODE", click_id="gclid1",
                                  utm_medium="cpc", utm_campaign="NR_google_W1_A01_x", ts="2026-12-30T10:00:00Z"))
    o = ledger.order_economics(con, "o4")
    assert o["collision"] and o["commission_held"]
    assert ledger.sync_holds(con) == 1
    con.execute("update commission_holds set status='voided' where order_id='o4'")
    assert ledger.order_economics(con, "o4")["commission"] == 0


def test_order_events_are_append_only(con):
    _setup(con)
    ledger.record(con, OrderEvent(order_id="o5", sku="SKU", gross=82.0))
    with pytest.raises(Exception):
        con.execute("update order_events set gross=1 where order_id='o5'")
    with pytest.raises(Exception):
        con.execute("delete from order_events where order_id='o5'")


def test_demo_economics(demo):
    s = ledger.summary(demo)
    a01 = next(c for c in ledger.cell_rollup(demo) if c["cell"] == "A01")
    assert a01["orders"] >= 13 and a01["profit_after_ads"] > 0
    assert "contribution" in s
