"""Incremental facts: per-order economics and per-cell-day totals, kept up to date from change logs.

v0.1 recomputed every order's economics on every read (one query per order) and summed daily metrics
per cell with two queries per cell. At 50,000 cells that is the slow part of a sweep. v0.2 keeps two
derived tables:

- `order_facts`: one row per purchased order with its full economics (JSON) and the columns the
  checks group by. Triggers on `order_events` and `commission_holds` put changed orders in
  `dirty_orders`; `refresh()` recomputes only those.
- `cell_day`: spend, clicks, orders, sales and contribution per (cell, date), split into all orders
  and ad-attributed orders. Triggers on `daily_metrics` mark changed (cell, date) pairs in
  `dirty_cell_days`; order changes mark their (cell, date) too.

Anything the economics depend on that has no trigger (ledger settings, partners, SKU costs, time zone)
is hashed into a fingerprint; when it changes, everything is rebuilt. `rebuild()` recomputes from scratch
and must give exactly the same tables as the incremental path (tested).
"""
from __future__ import annotations

import hashlib
import json

from .db import rows, tx

FACT_COLS = ("order_id", "cell", "date", "channel", "ads", "sold", "contribution", "commission", "refund_share",
             "net_revenue", "ts", "econ")


def fingerprint(con, s: dict) -> str:
    parts = [s["ledger"], s["general"]["timezone"], s["general"]["currency"],
             rows(con, "select * from partners order by id"), rows(con, "select * from sku_costs order by sku")]
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]


def _meta(con, k):
    r = con.execute("select v from facts_meta where k=?", (k,)).fetchone()
    return r["v"] if r else None


def _orders_econ(con, ids: list[str] | None, s: dict) -> list[dict]:
    """Economics for the given purchased orders (None = all), loading events and holds in bulk."""
    from .ledger import _partners, economics_from
    partners = _partners(con)
    costs = {r["sku"]: r for r in rows(con, "select * from sku_costs")}
    holds = {r["order_id"]: r["status"] for r in rows(con, "select order_id, status from commission_holds")}
    ev: dict = {}
    if ids is None:
        it = rows(con, "select * from order_events order by order_id, ts, id")
    else:
        it = []
        for i in range(0, len(ids), 500):
            chunk = ids[i:i + 500]
            it += rows(con, f"select * from order_events where order_id in ({','.join('?' * len(chunk))}) order by order_id, ts, id", chunk)
    for e in it:
        ev.setdefault(e["order_id"], []).append(e)
    out = []
    for oid, es in ev.items():
        try:
            o = economics_from(es, s, partners, costs, holds.get(oid))
        except (ValueError, TypeError):
            o = None
        if o:
            out.append(o)
    return out


def _fact_row(o: dict) -> tuple:
    return (o["order_id"], o["cell"], o["date"], o["channel"], 1 if o["channel"].startswith("ads:") else 0,
            1 if o["refund_share"] < 0.999 else 0, o["contribution"], o["commission"], o["refund_share"], o["net_revenue"],
            o["ts"], json.dumps(o, default=str))


def _cell_days(con, pairs: set) -> None:
    """Recompute cell_day rows for the given (cell, date) pairs."""
    pairs = {p for p in pairs if p[0]}
    for cell, date in pairs:
        con.execute("delete from cell_day where cell=? and date=?", (cell, date))
        m = con.execute("select coalesce(sum(spend),0) s, coalesce(sum(clicks),0) c, coalesce(sum(impressions),0) i"
                        " from daily_metrics where cell=? and date=?", (cell, date)).fetchone()
        o = con.execute("select count(*) n, coalesce(sum(sold),0) sold, coalesce(sum(contribution),0) con,"
                        " coalesce(sum(case when ads=1 then sold end),0) asold,"
                        " coalesce(sum(case when ads=1 then contribution end),0) acon from order_facts where cell=? and date=?",
                        (cell, date)).fetchone()
        if m["s"] or m["c"] or m["i"] or o["n"]:
            con.execute("insert into cell_day values(?,?,?,?,?,?,?,?,?,?)",
                        (cell, date, m["s"], m["c"], m["i"], o["n"], o["sold"], o["con"], o["asold"], o["acon"]))


def refresh(con, s: dict | None = None) -> dict:
    """Bring order_facts and cell_day up to date. Returns {"orders": n, "cell_days": n, "rebuilt": bool}."""
    from .config import load as load_settings
    s = s or load_settings(con)
    fp = fingerprint(con, s)
    if _meta(con, "fingerprint") != fp:
        return rebuild(con, s)
    dirty = [r["order_id"] for r in con.execute("select order_id from dirty_orders")]
    dcd = {(r["cell"], r["date"]) for r in con.execute("select cell, date from dirty_cell_days")}
    if not dirty and not dcd:
        return {"orders": 0, "cell_days": 0, "rebuilt": False}
    with tx(con):
        if dirty:
            for i in range(0, len(dirty), 500):
                chunk = dirty[i:i + 500]
                q = ",".join("?" * len(chunk))
                dcd |= {(r["cell"], r["date"]) for r in con.execute(f"select cell, date from order_facts where order_id in ({q})", chunk)}
                con.execute(f"delete from order_facts where order_id in ({q})", chunk)
            for o in _orders_econ(con, dirty, s):
                con.execute(f"insert into order_facts values({','.join('?' * len(FACT_COLS))})", _fact_row(o))
                dcd.add((o["cell"], o["date"]))
            con.execute("delete from dirty_orders")
        _cell_days(con, dcd)
        con.execute("delete from dirty_cell_days")
    return {"orders": len(dirty), "cell_days": len(dcd), "rebuilt": False}


def rebuild(con, s: dict | None = None) -> dict:
    from .config import load as load_settings
    s = s or load_settings(con)
    with tx(con):
        con.execute("delete from order_facts")
        con.execute("delete from cell_day")
        econ = _orders_econ(con, None, s)
        con.executemany(f"insert into order_facts values({','.join('?' * len(FACT_COLS))})", [_fact_row(o) for o in econ])
        con.execute("""insert into cell_day(cell, date, spend, clicks, impressions)
                       select cell, date, sum(spend), sum(clicks), sum(impressions) from daily_metrics
                       where cell is not null group by cell, date""")
        for r in rows(con, """select cell, date, count(*) n, sum(sold) sold, sum(contribution) con,
                                     coalesce(sum(case when ads=1 then sold end),0) asold,
                                     coalesce(sum(case when ads=1 then contribution end),0) acon
                              from order_facts where cell is not null group by cell, date"""):
            cur = con.execute("update cell_day set orders=?, sales=?, contribution=?, ads_sales=?, ads_contribution=? where cell=? and date=?",
                              (r["n"], r["sold"], r["con"], r["asold"], r["acon"], r["cell"], r["date"]))
            if not cur.rowcount:
                con.execute("insert into cell_day values(?,?,0,0,0,?,?,?,?,?)",
                            (r["cell"], r["date"], r["n"], r["sold"], r["con"], r["asold"], r["acon"]))
        con.execute("delete from dirty_orders")
        con.execute("delete from dirty_cell_days")
        con.execute("insert or replace into facts_meta values('fingerprint', ?)", (fingerprint(con, s),))
    return {"orders": len(econ), "cell_days": con.execute("select count(*) n from cell_day").fetchone()["n"], "rebuilt": True}


def orders(con, s: dict | None = None) -> list[dict]:
    """Every purchased order's economics, from the facts table (refreshed first)."""
    refresh(con, s)
    return [json.loads(r["econ"]) for r in con.execute("select econ from order_facts order by ts, order_id")]
