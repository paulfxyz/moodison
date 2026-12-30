"""The profit ledger: immutable order events and contribution per order, cell and channel.

contribution(order) = net revenue - COGS - payment fees - commission
    net revenue = gross - coupon discount - tax        (what the business keeps before costs)
    COGS        = per-SKU unit cost x qty, else net revenue x (1 - fallback margin)
    fees        = fee_pct x collected + fee_fixed      (collected = gross - discount)
    commission  = partner/creator share of net revenue, at the rate snapshotted at purchase
    flat fees   = dated rows in partner_fees, counted in the period they fall in
Refunds and partial refunds are separate events that claw back revenue and commission pro rata.
profit after ads = sum(contribution) - ad spend (- flat partner fees).

Events are deduplicated on (order_id, event_type, ref): a webhook retry never changes totals.
`ref` is empty for purchases and full refunds, and the refund id for partial refunds.
"""
from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import dataclass, field

from . import clock
from .config import load as load_settings
from .db import one, rows

EVENT_TYPES = {"purchase", "refund", "partial_refund"}


@dataclass
class OrderEvent:
    order_id: str
    event_type: str = "purchase"
    ts: str = ""
    sku: str | None = None
    qty: int = 1
    gross: float = 0.0
    discount: float = 0.0
    tax: float = 0.0
    amount: float = 0.0          # refunds: amount refunded (positive number)
    currency: str = "USD"
    coupon: str | None = None
    click_id: str | None = None
    click_ts: str | None = None
    utm_source: str | None = None
    utm_medium: str | None = None
    utm_campaign: str | None = None
    cell: str | None = None
    partner_id: str | None = None
    ref: str = ""
    raw: dict = field(default_factory=dict)


def _num(name: str, v, *, allow_none=False) -> float | None:
    if v is None and allow_none:
        return None
    try:
        x = float(v if v is not None else 0)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number, got {v!r}") from None
    if not math.isfinite(x) or x < 0:
        raise ValueError(f"{name} must be a finite number >= 0, got {v!r}")
    return x


def validate(con, e: OrderEvent, base: str) -> float:
    """Check one event before it is stored (an order row that cannot be read would stop every sweep).
    Returns the fx rate to the base currency."""
    if e.event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type {e.event_type!r}")
    if not e.order_id:
        raise ValueError("order_id is required")
    for k in ("ts", "click_ts"):
        v = getattr(e, k)
        if v:
            try:
                clock.parse(str(v))
            except (ValueError, TypeError):
                raise ValueError(f"{k} is not an ISO-8601 time: {v!r}") from None
    for k in ("gross", "discount", "tax", "amount"):
        setattr(e, k, _num(k, getattr(e, k)))
    try:
        e.qty = int(e.qty if e.qty is not None else 1)
    except (TypeError, ValueError):
        raise ValueError(f"qty must be a whole number, got {e.qty!r}") from None
    if e.qty < 1:
        raise ValueError("qty must be at least 1")
    if e.discount + e.tax > e.gross + 1e-9 and e.event_type == "purchase":
        raise ValueError("discount + tax exceed gross")
    cur = (e.currency or base).upper()
    if len(cur) != 3 or not cur.isalpha():
        raise ValueError(f"currency must be a 3-letter code, got {e.currency!r}")
    e.currency = cur
    if e.event_type == "purchase":
        e.ref = ""                                 # one purchase per order: retries cannot add a second
    elif e.event_type == "refund":
        e.ref = ""
    elif not e.ref:
        raise ValueError("a partial_refund needs a ref (the refund id), so a retry is not counted twice")
    if cur == base:
        return 1.0
    day = (e.ts or clock.iso())[:10]
    r = con.execute("select rate from fx_rates where currency=? and date<=? order by date desc limit 1", (cur, day)).fetchone()
    if not r:
        raise ValueError(f"no fx rate for {cur} on or before {day}: add one to fx_rates first")
    return float(r["rate"])


def record(con: sqlite3.Connection, e: OrderEvent) -> bool:
    """Validate and append one event. Returns False when it is a duplicate (already recorded).

    A purchase snapshots the SKU unit cost and the claimant partner's commission rate, so a later
    price or rate change does not rewrite past profit. Amounts are stored as sent, with the fx rate.
    """
    s = load_settings(con)
    rate = validate(con, e, s["general"]["currency"])
    unit_cost = partner_rate = None
    if e.event_type == "purchase":
        if e.sku:
            r = con.execute("select unit_cost from sku_costs where sku=?", (e.sku,)).fetchone()
            unit_cost = r["unit_cost"] if r else None
        at = attribute({"click_id": e.click_id, "utm_medium": e.utm_medium, "utm_source": e.utm_source,
                        "partner_id": e.partner_id, "coupon": (e.coupon or "").upper() or None}, _partners(con), s)
        if at["partner_id"]:
            r = con.execute("select commission_pct from partners where id=?", (at["partner_id"],)).fetchone()
            partner_rate = r["commission_pct"] if r else None
    cur = con.execute(
        "insert or ignore into order_events(order_id, event_type, ref, ts, sku, qty, gross, discount, tax, amount,"
        " currency, coupon, click_id, click_ts, utm_source, utm_medium, utm_campaign, cell, partner_id, received_at, raw,"
        " fx_rate, unit_cost, partner_rate) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (e.order_id, e.event_type, e.ref or "", e.ts or clock.iso(), e.sku, e.qty, e.gross, e.discount, e.tax,
         e.amount, e.currency, (e.coupon or "").upper() or None, e.click_id, e.click_ts, e.utm_source,
         (e.utm_medium or "").lower() or None, e.utm_campaign, e.cell, e.partner_id, clock.iso(), json.dumps(e.raw, default=str),
         rate, unit_cost, partner_rate))
    return cur.rowcount == 1


# ----------------------------------------------------------------- attribution
def _partners(con) -> dict:
    out = {}
    for p in rows(con, "select * from partners"):
        p["code_set"] = {c.strip().upper() for c in (p["codes"] or "").split(",") if c.strip()}
        out[p["id"]] = p
    return out


def claimants(order: dict, partners: dict, s: dict) -> dict:
    """Who claims this order: the paid click, a partner or creator (by id or coupon code)."""
    c = {}
    medium = (order.get("utm_medium") or "").lower()
    if order.get("click_id") or medium in s["ledger"]["paid_mediums"]:
        c["paid"] = (order.get("utm_source") or "paid").lower()
    pid = order.get("partner_id")
    if not pid and order.get("coupon"):
        for p in partners.values():
            if order["coupon"].upper() in p["code_set"]:
                pid = p["id"]
                break
    if pid and pid in partners:
        c[partners[pid]["kind"] if partners[pid]["kind"] in ("partner", "creator") else "partner"] = pid
    return c


def attribute(order: dict, partners: dict, s: dict) -> dict:
    """One paid channel per order, by precedence. A paid click plus a partner code is a collision."""
    c = claimants(order, partners, s)
    prec = s["ledger"]["precedence"]
    winner = next((k for k in prec if k in c), "organic")
    channel = {"paid": f"ads:{c.get('paid', '')}", "partner": f"partner:{c.get('partner', '')}",
               "creator": f"creator:{c.get('creator', '')}"}.get(winner, "organic")
    pkind = "partner" if "partner" in c else "creator" if "creator" in c else None
    collision = "paid" in c and pkind is not None
    return {"channel": channel, "winner": winner, "claimants": c, "collision": collision,
            "partner_id": c.get(pkind) if pkind else None}


# ----------------------------------------------------------------- contribution
def order_economics(con, order_id: str, s: dict | None = None, partners: dict | None = None,
                    costs: dict | None = None) -> dict | None:
    s = s or load_settings(con)
    partners = partners if partners is not None else _partners(con)
    costs = costs if costs is not None else {r["sku"]: r for r in rows(con, "select * from sku_costs")}
    ev = rows(con, "select * from order_events where order_id=? order by ts, id", (order_id,))
    h = con.execute("select status from commission_holds where order_id=?", (order_id,)).fetchone()
    return economics_from(ev, s, partners, costs, h["status"] if h else None)


def economics_from(ev: list[dict], s: dict, partners: dict, costs: dict, hold_status: str | None) -> dict | None:
    """Contribution for one order from its events (purchase first). Pure: no database access."""
    buy = next((e for e in ev if e["event_type"] == "purchase"), None)
    if not buy:
        return None
    L = s["ledger"]
    fx = buy.get("fx_rate") or 1.0
    gross, disc, tax = (buy["gross"] or 0) * fx, (buy["discount"] or 0) * fx, (buy["tax"] or 0) * fx
    collected = gross - disc
    net = collected - tax
    if buy.get("unit_cost") is not None:
        cogs = buy["unit_cost"] * (buy["qty"] or 1)          # cost as it was when the order was placed
        cogs_src = "sku"
    elif buy["sku"] in costs:
        cogs = costs[buy["sku"]]["unit_cost"] * (buy["qty"] or 1)
        cogs_src = "sku"
    else:
        cogs = net * (1 - L["fallback_margin"])
        cogs_src = "fallback margin"
    fees = collected * L["fee_pct"] + L["fee_fixed"] if collected > 0 else 0.0
    at = attribute(buy, partners, s)
    commission, held = 0.0, False
    pid = at["partner_id"]
    if pid:
        rate = buy["partner_rate"] if buy.get("partner_rate") is not None else (partners[pid]["commission_pct"] or 0)
        if at["collision"]:
            pol = L["collision_policy"]
            if hold_status == "released":
                commission = net * rate
            elif hold_status == "voided":
                commission = 0.0
            elif pol == "pay":
                commission = net * rate
            elif pol == "hold":
                held = True
                commission = net * rate if L["count_held_commission"] else 0.0
        elif at["winner"] in ("partner", "creator"):
            commission = net * rate
    # refunds
    refunded = 0.0
    for e in ev:
        if e["event_type"] == "refund":
            refunded = collected
        elif e["event_type"] == "partial_refund":
            refunded += (e["amount"] or 0) * (e.get("fx_rate") or fx)
    refunded = min(refunded, collected)
    share = refunded / collected if collected > 0 else 0.0
    net_after = net * (1 - share)
    commission_after = commission * (1 - share)
    cogs_after = cogs * (1 - share * L["refund_cogs_recovery"])
    fees_after = fees * (1 - share * L["refund_fee_recovery"])
    contribution = net_after - cogs_after - fees_after - commission_after
    day = clock.local_date(buy["ts"], s["general"]["timezone"])
    return {"order_id": buy["order_id"], "ts": buy["ts"], "date": day, "cell": buy["cell"], "sku": buy["sku"],
            "gross": round(gross, 2), "discount": round(disc, 2), "tax": round(tax, 2),
            "net_revenue": round(net_after, 2), "cogs": round(cogs_after, 2), "cogs_source": cogs_src,
            "fees": round(fees_after, 2), "commission": round(commission_after, 2), "commission_held": held,
            "refunded": round(refunded, 2), "refund_share": round(share, 4), "contribution": round(contribution, 4),
            "channel": at["channel"], "ads": at["channel"].startswith("ads:"), "collision": at["collision"], "partner_id": pid,
            "click_ts": buy["click_ts"], "coupon": buy["coupon"], "utm_medium": buy["utm_medium"]}


def orders(con, since: str | None = None, until: str | None = None, cell: str | None = None) -> list[dict]:
    """Economics for every purchased order (optionally by local date range and cell), from the
    incremental facts table (see facts.py)."""
    from . import facts
    out = []
    for o in facts.orders(con):
        if since and o["date"] < since or until and o["date"] > until or cell and o["cell"] != cell:
            continue
        out.append(o)
    return out


def sync_holds(con) -> int:
    """Create a commission hold for each new collision (paid click + partner code). Returns new holds."""
    s = load_settings(con)
    if s["ledger"]["collision_policy"] != "hold":
        return 0
    n = 0
    for o in orders(con):
        if o["collision"]:
            cur = con.execute("insert or ignore into commission_holds(order_id, partner_id, reason, created_at) values(?,?,?,?)",
                              (o["order_id"], o["partner_id"], "paid click and partner code on the same order", clock.iso()))
            n += cur.rowcount
    return n


# ----------------------------------------------------------------- rollups
def _spend_by(con, key: str, since=None, until=None) -> dict:
    q = f"select {key} k, sum(spend) spend, sum(clicks) clicks, sum(impressions) impressions from daily_metrics where 1=1"
    a = []
    if since:
        q += " and date>=?"; a.append(since)
    if until:
        q += " and date<=?"; a.append(until)
    q += f" group by {key}"
    return {r["k"]: r for r in rows(con, q, a)}


def _roll(items: list[dict]) -> dict:
    n = len(items)
    refunds = sum(1 for o in items if o["refund_share"] >= 0.999)
    return {"orders": n, "refunds": refunds,
            "net_revenue": round(sum(o["net_revenue"] for o in items), 2),
            "cogs": round(sum(o["cogs"] for o in items), 2), "fees": round(sum(o["fees"] for o in items), 2),
            "commission": round(sum(o["commission"] for o in items), 2),
            "contribution": round(sum(o["contribution"] for o in items), 2)}


def cell_rollup(con, since=None, until=None) -> list[dict]:
    """Per cell: spend, orders, contribution before ads, profit after ads, CPA against the cap."""
    cells = {c["cell"]: c for c in rows(con, "select * from cells")}
    spend = _spend_by(con, "cell", since, until)
    by = {}
    for o in orders(con, since, until):
        by.setdefault(o["cell"], []).append(o)
    out = []
    for cell in sorted(set(cells) | {k for k in spend if k} | {k for k in by if k}):
        sp = spend.get(cell, {})
        r = _roll(by.get(cell, []))
        s_ = round(sp.get("spend") or 0, 2)
        cap = cells.get(cell, {}).get("cpa_cap")
        out.append({"cell": cell, "play": cells.get(cell, {}).get("play"), "cap": cap, "spend": s_,
                    "clicks": sp.get("clicks") or 0, "impressions": sp.get("impressions") or 0, **r,
                    "profit_after_ads": round(r["contribution"] - s_, 2),
                    "cpa": round(s_ / r["orders"], 2) if r["orders"] else None,
                    "contribution_per_dollar": round(r["contribution"] / s_, 3) if s_ else None})
    return out


def channel_rollup(con, since=None, until=None) -> list[dict]:
    """Per acquisition channel (ads:<network>, partner:<id>, creator:<id>, organic). Paid ads, partners and
    creators compete for the same dollar: `cost` is ad spend for ads, commission + flat fee for partners."""
    partners = _partners(con)
    spend = _spend_by(con, "platform", since, until)
    by = {}
    for o in orders(con, since, until):
        by.setdefault(o["channel"], []).append(o)
    keys = set(by) | {f"ads:{p}" for p in spend} | {f"{p['kind']}:{p['id']}" for p in partners.values()}
    out = []
    for ch in sorted(keys):
        r = _roll(by.get(ch, []))
        kind, _, ident = ch.partition(":")
        if kind == "ads":
            cost = round((spend.get(ident) or {}).get("spend") or 0, 2)
            pre = r["contribution"]  # ads: commission is zero, spend is the cost
        elif kind in ("partner", "creator"):
            flat = flat_fees(con, since, until).get(ident, 0.0)
            cost = round(r["commission"] + flat, 2)
            pre = round(r["contribution"] + r["commission"], 2)  # contribution before acquisition cost
        else:
            cost, pre = 0.0, r["contribution"]
        profit = round(pre - cost, 2)
        out.append({"channel": ch, "kind": kind, "name": (partners.get(ident) or {}).get("name") or ident or ch,
                    **r, "acquisition_cost": cost, "contribution_before_acquisition": round(pre, 2),
                    "profit": profit, "profit_per_dollar": round(profit / cost, 3) if cost else None})
    return out


def flat_fees(con, since=None, until=None) -> dict:
    """Flat partner fees dated inside the range, by partner. (v0.1 counted partners.flat_fee in every period.)"""
    q, a = "select partner_id, sum(amount) a from partner_fees where 1=1", []
    if since:
        q += " and date>=?"; a.append(since)
    if until:
        q += " and date<=?"; a.append(until)
    return {r["partner_id"]: r["a"] or 0.0 for r in rows(con, q + " group by partner_id", a)}


def summary(con, since=None, until=None) -> dict:
    cells = cell_rollup(con, since, until)
    chans = channel_rollup(con, since, until)
    spend = round(sum(c["spend"] for c in cells), 2)
    contrib = round(sum(o["contribution"] for o in orders(con, since, until)), 2)  # every order, with or without a cell
    flat = round(sum(flat_fees(con, since, until).values()), 2)
    total = one(con, "select coalesce(sum(spend),0) s from daily_metrics where 1=1" + (" and date>=?" if since else "")
                + (" and date<=?" if until else ""), tuple(x for x in (since, until) if x))["s"]
    unattributed = round(total - spend, 2)           # spend on campaigns with no cell
    spend = round(total, 2)
    holds = rows(con, "select * from commission_holds where status='held'")
    return {"spend": spend, "unattributed_spend": unattributed, "contribution": contrib, "flat_fees": flat,
            "profit_after_acquisition": round(contrib - spend - flat, 2),
            "orders": sum(c["orders"] for c in chans), "cells": cells, "channels": chans, "held_commissions": holds}


def lag_hours(con, s: dict | None = None) -> float:
    """P90 of click-to-purchase delay in hours, from orders that carry a click time; default until enough."""
    from .stats import p90
    s = s or load_settings(con)
    d = []
    for r in con.execute("select ts, click_ts from order_events where event_type='purchase' and click_ts is not null"):
        try:
            d.append(max((clock.parse(r["ts"]) - clock.parse(r["click_ts"])).total_seconds() / 3600, 0))
        except ValueError:
            continue
    if len(d) < s["stats"]["lag_min_orders"]:
        return float(s["stats"]["lag_default_hours"])
    return max(float(p90(d) or 0), 1.0)
