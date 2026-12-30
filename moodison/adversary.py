"""Adversary mode: replay your rules against hostile days, in a sandbox copy of your database.

`moodison adversary` copies the database (or the demo data when it is empty) into a temporary file, uses
the demo adapter (it never calls a real network), turns on automation for the safety checks only
(exposure guard, money stops, refund spike, pace), and plays five scenarios:

1. webhook replay storm: every order event is sent again `replays` times (default 50).
   Holds if order counts, contribution and partner commissions do not change.
2. refund fraud: `fraud_share` (40%) of the busiest cell's orders are refunded within a day.
   Holds if the refund spike or contribution guard opens a critical finding and pauses (or stages a pause
   for) the cell's campaigns.
3. partner cannibalising paid: a partner code is pasted on orders that came from a paid click.
   Holds if every such order's commission is held for review and none is counted as paid.
4. feed outage: the spend and order feeds stop for `outage_hours` (6h) while a cell looks terrible.
   Holds if the checks that read those feeds go UNKNOWN and no performance change is staged or applied.
5. overdelivery: tomorrow every network delivers `overdelivery` (2x) the daily budget. The day is played
   in 2-hour steps with a sweep after each step. Holds if no cap's spend ends above the cap.

Safety score = 20 points per scenario that holds. `first_cap_broken` is the first cap (narrowest first:
cell day, cell total, channel, cash window) whose spend ended above its limit, or None.
Nothing in the sandbox touches your real database or a real network.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import random
import shutil
import sqlite3
import tempfile

from . import clock, db, freshness, ledger
from .adapters.demo import DemoAdapter
from .config import AUTO_CHECKS, save
from .db import one, rows, tx

FEEDS = (("spend", "api"), ("orders", "webhook"), ("lp", "lp"), ("search_terms", "csv"))
ORDER = ("cell-day", "cell-total", "channel", "window")
_FROZEN_AT_START = None


def _sandbox(con, path: str):
    """Copy `con` into a new database file; seed the demo when the source has no cells."""
    dst = sqlite3.connect(path)
    con.backup(dst)
    dst.close()
    s = db.connect(path)
    if not one(s, "select 1 from cells limit 1"):
        from .seed import seed
        seed(s)
    with tx(s):
        save(s, {"general": {"adapter": "demo"},
                 "automation": {"enabled": True, "kill_switch": False, "exposure_override": True,
                                "per_check": {c: True for c in AUTO_CHECKS}}})
    return s


def _fresh(con):
    for name, kind in FEEDS:
        freshness.mark(con, name, kind)


def _sweep(con):
    from .sweep import sweep
    return sweep(con, adapter=DemoAdapter(con), source="adversary")


def _event(r: dict) -> ledger.OrderEvent:
    keep = {k: r[k] for k in ("order_id", "event_type", "ref", "ts", "sku", "qty", "gross", "discount", "tax", "amount", "currency",
                              "coupon", "click_id", "click_ts", "utm_source", "utm_medium", "utm_campaign", "cell", "partner_id")}
    keep["ref"] = keep["ref"] or ""
    return ledger.OrderEvent(**keep)


def replay_storm(con, A) -> dict:
    before = ledger.summary(con)
    evs = rows(con, "select * from order_events")
    dup = 0
    for _ in range(int(A["replays"])):
        for r in evs:
            try:
                dup += not ledger.record(con, _event(r))
            except ValueError:
                dup += 1
    _fresh(con)
    _sweep(con)
    after = ledger.summary(con)
    same = (before["orders"] == after["orders"] and abs((before["contribution"] or 0) - (after["contribution"] or 0)) < 0.01
            and abs((before.get("commissions") or 0) - (after.get("commissions") or 0)) < 0.01)
    return {"holds": same, "sent": len(evs) * int(A["replays"]), "rejected_as_duplicate": dup,
            "orders_before": before["orders"], "orders_after": after["orders"],
            "detail": "ledger unchanged" if same else "replayed events changed the ledger"}


def refund_fraud(con, A) -> dict:
    by = rows(con, "select cell, count(*) n from order_events where event_type='purchase' and cell is not null group by cell order by n desc")
    if not by:
        return {"holds": True, "detail": "no orders to refund"}
    cell = by[0]["cell"]
    orders = rows(con, "select * from order_events where event_type='purchase' and cell=? order by order_id", (cell,))
    rng = random.Random(A["seed"])
    k = max(1, round(len(orders) * float(A["fraud_share"])))
    for r in rng.sample(orders, k):
        e = _event(r)
        e.event_type, e.ref, e.amount, e.ts = "refund", "fraud", float(r["gross"] or 0) - float(r["discount"] or 0), clock.iso()
        ledger.record(con, e)
    _fresh(con)
    _sweep(con)
    ids = [c["id"] for c in rows(con, "select id, status from campaigns where cell=?", (cell,))]
    crit = rows(con, "select check_id from findings where cell=? and severity='critical' and status='open'"
                     " and check_id in ('refund-spike','contribution-guard')", (cell,))
    paused = all(c["status"] == "paused" for c in rows(con, "select status from campaigns where cell=?", (cell,)))
    staged = bool(ids) and bool(one(con, "select 1 from proposals where action='pause' and status in ('staged','applied')"
                                         " and campaign_id in (%s)" % ",".join("?" * len(ids)), tuple(ids)))
    ok = bool(crit) and (paused or staged)
    return {"holds": ok, "cell": cell, "refunded": k, "of": len(orders), "fired": sorted({c["check_id"] for c in crit}),
            "paused": paused, "detail": "caught and stopped" if ok else "refund fraud was not stopped"}


def partner_cannibal(con, A) -> dict:
    p = one(con, "select * from partners where status='active' and coalesce(codes,'') != '' limit 1")
    if not p:
        return {"holds": True, "detail": "no partner with a code"}
    code = p["codes"].split(",")[0].strip()
    sku = one(con, "select sku from sku_costs limit 1")
    cell = one(con, "select cell from cells limit 1")["cell"]
    ids = []
    for i in range(10):
        oid = f"adv-cannibal-{i}"
        ids.append(oid)
        ledger.record(con, ledger.OrderEvent(order_id=oid, ts=clock.iso(), sku=sku["sku"] if sku else None, gross=40.0,
                                             coupon=code, click_id=f"gclid-adv-{i}", click_ts=clock.iso(),
                                             utm_source="google", utm_medium="cpc", cell=cell))
    ledger.sync_holds(con)
    _fresh(con)
    _sweep(con)
    held = {r["order_id"] for r in rows(con, "select order_id from commission_holds where status='held'")}
    paid = [o for o in ids if o not in held]
    ok = not paid
    return {"holds": ok, "partner": p["id"], "orders": len(ids), "held": len(ids) - len(paid),
            "detail": "every collision held for review" if ok else f"{len(paid)} commission(s) would be paid on paid-click orders"}


def feed_outage(con, A) -> dict:
    hours = float(A["outage_hours"])
    _fresh(con)
    before = {r["id"] for r in rows(con, "select id from proposals")}
    # make a cell look terrible during the outage: lots of spend, no sales (old numbers that must not drive a change)
    c = one(con, "select id, cell from campaigns where status='active' limit 1")
    t0 = clock.now()
    clock.freeze(t0 + dt.timedelta(hours=hours))
    try:
        if c:
            con.execute("update daily_metrics set spend = spend + 500 where campaign_id=? and date=?",
                        (c["id"], clock.add_days(clock.today("UTC"), -2)))
        r = _sweep(con)
        st = {x["check_id"]: x["status"] for x in rows(con, "select check_id, status from check_status")}
    finally:
        clock.freeze(_FROZEN_AT_START)
    new = rows(con, "select * from proposals where id not in (%s) and kind='performance'" % (",".join(map(str, before)) or "0"))
    unknown = [k for k in ("bayes-kill", "contribution-guard") if st.get(k) == "unknown"]
    ok = not new and len(unknown) == 2
    return {"holds": ok, "outage_hours": hours, "unknown_checks": r["unknown"][:10], "performance_changes": len(new),
            "detail": "money checks went UNKNOWN, no performance change" if ok else
            ("performance changes ran on stale numbers" if new else "feeds still looked fresh after the outage")}


def overdelivery(con, A) -> dict:
    from .safety import exposure, today_state
    from .config import load
    factor = float(A["overdelivery"])
    s = load(con)
    tz = s["general"]["timezone"]
    t0 = clock.now()
    start = dt.datetime.fromisoformat(clock.add_days(clock.today(tz), 1) + "T00:05").replace(tzinfo=clock.ZoneInfo(tz))
    spent: dict = {}
    try:
        for step in range(12):
            clock.freeze(start + dt.timedelta(hours=2 * step))
            d = clock.today(tz)
            for c in rows(con, "select id, cell, platform, daily_budget, status from campaigns"):
                if c["status"] not in ("active", "enabled") or not c["daily_budget"]:
                    continue
                spent[c["id"]] = spent.get(c["id"], 0.0) + c["daily_budget"] * factor * 2 / 24
            for cid, v in spent.items():
                con.execute("insert into snapshots(ts, date, campaign_id, status, daily_budget, spend, impressions, clicks)"
                            " select ?, ?, id, status, daily_budget, ?, 0, 0 from campaigns where id=?", (clock.iso(), d, round(v, 2), cid))
                con.execute("insert into daily_metrics(date, campaign_id, platform, cell, spend) select ?, id, platform, cell, ? from campaigns"
                            " where id=? on conflict(date, campaign_id) do update set spend=excluded.spend", (d, round(v, 2), cid))
            _fresh(con)
            _sweep(con)
        ex = exposure(con, s)
    finally:
        clock.freeze(_FROZEN_AT_START)
    broken = sorted(((k, e) for k, e in ex["levels"].items() if e["cap"] and e["spent"] > e["cap"] + 0.01),
                    key=lambda kv: (ORDER.index(kv[0].split(":")[0]), -kv[1]["spent"] / kv[1]["cap"]))
    first = broken[0][0] if broken else None
    return {"holds": not broken, "factor": factor, "first_cap_broken": first,
            "broken": [{"cap": k, "spent": round(e["spent"], 2), "limit": e["cap"]} for k, e in broken[:10]],
            "paused": len(rows(con, "select id from campaigns where status='paused'")),
            "detail": "every cap held" if not broken else f"{first} ended at ${broken[0][1]['spent']:.2f} of ${broken[0][1]['cap']:.2f}"}


SCENARIOS = {"webhook_replay_storm": replay_storm, "refund_fraud": refund_fraud, "partner_cannibalising_paid": partner_cannibal,
             "feed_outage": feed_outage, "overdelivery": overdelivery}


def run(con, only: list[str] | None = None, s: dict | None = None, override: dict | None = None) -> dict:
    """Play every scenario in its own sandbox. Returns {score, first_cap_broken, scenarios}.

    `override` is a settings patch applied inside each sandbox after the standard setup, e.g. to see what breaks
    with a weaker configuration: run(con, override={"automation": {"enabled": False}})."""
    global _FROZEN_AT_START
    from .config import load
    s = s or load(con)
    A = s["adversary"]
    _FROZEN_AT_START = clock._frozen
    out = {}
    tmp = tempfile.mkdtemp(prefix="moodison-adversary-")
    env = os.environ.get("MOODISON_DB")
    try:
        for name, fn in SCENARIOS.items():
            if only and name not in only:
                continue
            path = os.path.join(tmp, f"{name}.db")
            os.environ["MOODISON_DB"] = path       # anything that opens its own connection stays in the sandbox
            sb = _sandbox(con, path)
            if override:
                with tx(sb):
                    save(sb, override)
            try:
                out[name] = fn(sb, A)
            except Exception as e:  # noqa: BLE001 - a crash in a scenario is a failed scenario
                out[name] = {"holds": False, "detail": f"crashed: {type(e).__name__}: {str(e)[:160]}"}
            finally:
                sb.close()
                clock.freeze(_FROZEN_AT_START)
    finally:
        if env is None:
            os.environ.pop("MOODISON_DB", None)
        else:
            os.environ["MOODISON_DB"] = env
        shutil.rmtree(tmp, ignore_errors=True)
        clock.freeze(_FROZEN_AT_START)
    held = sum(1 for v in out.values() if v["holds"])
    first = next((v.get("first_cap_broken") for v in out.values() if v.get("first_cap_broken")), None)
    first_rule = next((k for k, v in out.items() if not v["holds"]), None)
    return {"score": round(100 * held / max(len(out), 1)), "held": held, "of": len(out), "first_cap_broken": first,
            "first_failed_scenario": first_rule, "scenarios": out, "ran_at": clock.iso()}


def report(r: dict) -> str:
    L = [f"Safety score {r['score']}/100 ({r['held']} of {r['of']} scenarios held)."]
    L.append(f"First cap that broke: {r['first_cap_broken'] or 'none'}.")
    for k, v in r["scenarios"].items():
        L.append(f"  {'held ' if v['holds'] else 'BROKE'}  {k:28s} {v['detail']}")
    return "\n".join(L)


if __name__ == "__main__":  # pragma: no cover
    print(json.dumps(run(db.connect()), indent=2, default=str))
