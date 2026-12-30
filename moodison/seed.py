"""Synthetic demo data for "Nimbus Roam", a made-up travel eSIM shop that sells multi-line bundles.

Every name and number here is fictional. Dates are relative to today so the dashboard always has
something current. Cells: A01 Canada family bundle on Google (a winner), A02 Canada 5-line bundle on
Microsoft, A03 Japan group trip on Meta (spent with no sale), A04 Alps ski week on Google (expensive
clicks, overspending today), A05 Algarve beach week on Reddit (junk clicks), A06 Japan ski on Microsoft
(just started). Two comparison partners, a ski club and a creator sell on commission.
"""
from __future__ import annotations

import datetime as dt
import random

from . import clock, freshness, ledger, memory
from .config import save
from .db import tx

CELLS = [
    # cell, play, country, pack, sku, cap, daily_cap, total_cap, platform, budget, geo, landing
    ("A01", "Canada family bundle", "CA", "Canada 20 GB 4-line bundle", "CA-20G-4L", 18, 18, 270, "google", 11.0, "CA", "/canada-family"),
    ("A02", "Canada 5-line bundle", "CA", "Canada 20 GB 5-line bundle", "CA-20G-5L", 18, 18, 180, "microsoft", 5.0, "CA", "/canada-family"),
    ("A03", "Japan group trip", "JP", "Japan group bundle", "JP-GRP", 14, 14, 140, "meta", 4.0, "US,CA,GB", "/japan-group"),
    ("A04", "Alps ski week", "CH", "Alps ski 8d", "ALPS-8D", 10, 10, 100, "google", 6.0, "GB,DE,FR,NL", "/alps-ski"),
    ("A05", "Algarve beach week", "PT", "Algarve 7d", "PT-7D", 10, 10, 100, "reddit", 3.0, "GB,DE,IE", "/algarve"),
    ("A06", "Japan ski", "JP", "Japan group bundle", "JP-GRP", 14, 14, 140, "microsoft", 4.0, "US,AU", "/japan-ski"),
]
SKUS = [("CA-20G-4L", 52.00, 82.00, "Canada 20 GB, 4-line bundle"),
        ("CA-20G-5L", 71.00, 109.00, "Canada 20 GB, 5-line bundle"),
        ("JP-GRP", 58.00, 88.00, "Japan group bundle"),
        ("ALPS-8D", 27.00, 44.00, "Alps ski 8 days"),
        ("PT-7D", 21.00, 32.00, "Algarve 7 days")]
PARTNERS = [("compareasim", "Compare-a-SIM", "partner", 0.22, 0, "COMPARE15"),
            ("simscout", "SIM Scout reviews", "partner", 0.18, 0, "SCOUT10"),
            ("powderclub", "PowderClub ski club", "partner", 0.22, 0, "POWDER"),
            ("trailmums", "TrailMums blog (creator)", "creator", 0.27, 120, "TRAILMUMS")]
# per cell: (days of spend, total spend, clicks, sales)
PLAN = {"A01": (10, 104.0, 330, 14), "A02": (10, 41.0, 95, 1), "A03": (9, 34.0, 160, 0),
        "A04": (8, 19.5, 22, 1), "A05": (6, 14.0, 70, 0), "A06": (2, 5.0, 12, 0)}


NET_LIMITS = (  # network, min_daily, max_daily, max_campaigns, learning_days, learning_events, qps (demo placeholders)
    ("google", 1.0, None, 10000, 7, 30, 4.0), ("microsoft", 1.0, None, 10000, 7, 30, 2.0),
    ("meta", 1.0, None, 5000, 7, 50, 2.0), ("reddit", 5.0, None, 2000, 7, 50, 1.0), ("tiktok", 20.0, None, 999, 7, 50, 1.0))

DEMO_TEMPLATE = {
    "id": "canada-family-winter", "version": 1, "networks": ["google", "meta"], "daily_budget": 5.0, "cpa_cap": 18.0, "max_cells": 48,
    "axes": {"package": ["ca4", "ca5"], "country": ["CA", "US"], "moment": ["holidays", "ski-week"],
             "audience": ["family", "couples"], "language": ["en", "fr"],
             "angle": ["value", "no-roaming-bill", "four-lines-one-price", "set-up-at-home"]},
    "exclude": [{"country": "US", "language": "fr"}],
    "copy": {"headline": "{package} eSIM for {audience} trips: {angle}"},
}


def demo_batch(con) -> dict:
    """One draft batch waiting for approval, so the dashboard shows the factory."""
    from . import factory
    return factory.build_batch(con, DEMO_TEMPLATE, actor="seed")


def seed(con, days: int = 10) -> dict:
    rng = random.Random(42)
    tz = "Europe/Lisbon"
    now = clock.now()
    d0 = clock.today(tz)
    with tx(con):
        for t in ("cells", "sku_costs", "partners", "campaigns", "snapshots", "daily_metrics", "search_terms", "keywords",
                  "negatives", "geo_spend", "lp_events", "uploads", "checkout_orders", "windows", "channel_caps", "commission_holds",
                  "partner_fees", "campaign_map", "budget_reservations", "network_limits", "ad_accounts", "templates", "factory_cells", "batches", "jobs",
                  "decision_groups", "moments"):
            con.execute(f"delete from {t}")
        # demo moments (fictional dates relative to today): one live, one upcoming with a template, one ended
        con.executemany("insert into moments(id, country, start, end, type, label, template_id) values(?,?,?,?,?,?,?)", [
            ("holidays", "*", clock.add_days(d0, -10), clock.add_days(d0, 7), "holiday", "Winter holidays", ""),
            ("ski-week", "*", clock.add_days(d0, 45), clock.add_days(d0, 53), "school-break", "Ski week", "canada-family-winter"),
            ("autumn-break", "*", clock.add_days(d0, -70), clock.add_days(d0, -62), "school-break", "Autumn break", ""),
        ])
        con.execute("insert into windows values('W1', ?, ?, 7200)", (clock.add_days(d0, -days + 1), clock.add_days(d0, 20)))
        for ch, cap in (("google", 1500), ("microsoft", 450), ("meta", 600), ("reddit", 550)):
            con.execute("insert into channel_caps values('W1', ?, ?)", (ch, cap))
        # Demo network limits. The numbers are placeholders for the demo, not facts: check each network's
        # current docs and record verified_at before a real launch (the factory refuses limits older than 30 days).
        for net, mn, mx, maxc, ld, le, qps in NET_LIMITS:
            con.execute("insert into network_limits values(?,?,?,?,?,?,?,?,?,?,?)",
                        (net, mn, mx, maxc, ld, le, None, qps, "campaign", clock.iso(now - dt.timedelta(days=2)), "demo placeholder"))
            for i in (1, 2):
                con.execute("insert into ad_accounts(account_id, network, max_active, status) values(?,?,?, 'active')",
                            (f"nimbus-{net}-{i}", net, 400))
        for s in SKUS:
            con.execute("insert into sku_costs values(?,?,?,?)", s)
        for p in PARTNERS:
            con.execute("insert into partners(id, name, kind, commission_pct, flat_fee, codes) values(?,?,?,?,?,?)", p)
            if p[4]:   # a flat fee is a dated cost, paid once at the start of the window
                con.execute("insert into partner_fees(partner_id, date, amount, note) values(?,?,?,?)",
                            (p[0], clock.add_days(d0, -days + 1), p[4], "flat fee for the W1 window"))
        for cell, play, country, pack, sku, cap, dcap, tcap, plat, budget, geo, lp in CELLS:
            con.execute("insert into cells(cell, play, country, pack, sku, cpa_cap, daily_cap, total_cap, window, landing, intended_geo)"
                        " values(?,?,?,?,?,?,?,?,?,?,?)", (cell, play, country, pack, sku, cap, dcap, tcap, "W1", lp, geo))
            cid = f"{plat[:2]}-{cell}"
            name = f"NR_{plat}_W1_{cell}_{lp.strip('/')}"
            con.execute("insert into campaigns values(?,?,?,?,?,?,?,?,?,?)", (cid, plat, "nimbus-" + plat, name, cell, "active",
                                                                         budget, "daily", "USD", clock.iso()))
            ndays, spend, clicks, sales = PLAN[cell]
            # past days (yesterday and before); today handled by snapshots
            w = [rng.uniform(0.7, 1.3) for _ in range(ndays)]
            tot = sum(w)
            for i in range(ndays):
                date = clock.add_days(d0, -ndays + i)
                sp = round(spend * w[i] / tot, 2)
                ck = max(int(clicks * w[i] / tot), 0)
                pconv = 1 if plat == "meta" and i % 3 == 0 else 0
                con.execute("insert into daily_metrics values(?,?,?,?,?,?,?,?,?,?)",
                            (date, cid, plat, cell, sp, ck * rng.randint(12, 25), ck, pconv,
                             0.55 if cell == "A01" else None, 0.2 if cell == "A01" else None))
            # sales spread over the period
            for j in range(sales):
                day_ago = ndays - 1 - (j * ndays // max(sales, 1))
                ts = now - dt.timedelta(days=max(day_ago, 1), hours=rng.randint(1, 10))
                sku_row = next(x for x in SKUS if x[0] == sku)
                oid = f"NR-{cell}-{j + 1:03d}"
                partner = "COMPARE15" if (cell == "A01" and j == 4) else None
                ledger.record(con, ledger.OrderEvent(order_id=oid, ts=clock.iso(ts), sku=sku, gross=sku_row[2], coupon=partner,
                                                     click_id=f"gclid-{oid}", click_ts=clock.iso(ts - dt.timedelta(hours=rng.randint(1, 30))),
                                                     utm_source=plat, utm_medium="cpc", utm_campaign=name, cell=cell))
                con.execute("insert or replace into checkout_orders values(?,?,?,?)", (oid, clock.iso(ts), sku_row[2], "shop"))
                if not (cell == "A01" and j == 1):  # one upload never acknowledged
                    con.execute("insert or replace into uploads values(?,?,?,?,?)", (oid, plat, "ok", clock.iso(ts), clock.iso(ts)))
            # landing-page events for the last 2 days
            views = {"A01": 120, "A02": 50, "A03": 60, "A04": 18, "A05": 10, "A06": 8}[cell]
            cta = {"A01": 30, "A02": 9, "A03": 3, "A04": 4, "A05": 1, "A06": 1}[cell]
            for k in range(views):
                t = now - dt.timedelta(hours=rng.uniform(0.2, 40))
                con.execute("insert into lp_events values(?,?,?,?,?)", (clock.iso(t), cell, "view", plat, None))
                if k < cta:
                    con.execute("insert into lp_events values(?,?,?,?,?)", (clock.iso(t), cell, "cta", plat, None))
                    if k < cta * (0.6 if cell == "A01" else 0.4):
                        con.execute("insert into lp_events values(?,?,?,?,?)", (clock.iso(t), cell, "checkout", plat, None))
        # refunds
        ledger.record(con, ledger.OrderEvent(order_id="NR-A01-003", event_type="refund", ts=clock.iso(now - dt.timedelta(days=2))))
        ledger.record(con, ledger.OrderEvent(order_id="NR-A02-001", event_type="partial_refund", amount=21.80, ref="re_1",
                                             ts=clock.iso(now - dt.timedelta(days=1))))
        # partner and creator orders (no ad click)
        for i, (code, sku, days_ago) in enumerate([("COMPARE15", "CA-20G-4L", 6), ("COMPARE15", "JP-GRP", 4), ("SCOUT10", "CA-20G-4L", 3),
                                                   ("POWDER", "ALPS-8D", 5), ("POWDER", "ALPS-8D", 2), ("POWDER", "ALPS-8D", 1),
                                                   ("TRAILMUMS", "CA-20G-5L", 2)]):
            ts = now - dt.timedelta(days=days_ago, hours=3)
            price = next(x for x in SKUS if x[0] == sku)[2]
            oid = f"NR-P-{i + 1:03d}"
            ledger.record(con, ledger.OrderEvent(order_id=oid, ts=clock.iso(ts), sku=sku, gross=price, discount=round(price * 0.05, 2),
                                                 coupon=code, utm_source="partner", utm_medium="referral"))
            con.execute("insert or replace into checkout_orders values(?,?,?,?)", (oid, clock.iso(ts), price, "shop"))
        # today's intraday snapshots (every 2 hours so far)
        local = now.astimezone(__import__("zoneinfo").ZoneInfo(tz))
        hours = max(local.hour, 3)
        today_spend = {"A01": 7.4, "A02": 2.9, "A03": 2.1, "A04": 12.6, "A05": 2.2, "A06": 1.8}
        today_clicks = {"A01": 24, "A02": 7, "A03": 10, "A04": 13, "A05": 31, "A06": 4}
        for cell, *_rest in CELLS:
            plat = _rest[7]
            cid = f"{plat[:2]}-{cell}"
            steps = list(range(0, hours + 1, 2))
            for n_, h in enumerate(steps):
                f = (n_ + 1) / len(steps)
                ts = now - dt.timedelta(hours=hours - h)
                reach = 900 if plat == "meta" else 0
                con.execute("insert into snapshots values(?,?,?,?,?,?,?,?,?,?)",
                            (clock.iso(ts), d0, cid, "active", _rest[8], round(today_spend[cell] * f, 2),
                             int(today_clicks[cell] * f * 20), int(today_clicks[cell] * f), reach, 2600 if reach else 0))
            con.execute("insert or replace into daily_metrics(date, campaign_id, platform, cell, spend, impressions, clicks) values(?,?,?,?,?,?,?)",
                        (d0, cid, plat, cell, today_spend[cell], today_clicks[cell] * 20, today_clicks[cell]))
        # Algarve on Reddit: many clicks, few page requests (no lp rows beyond views above)
        # search terms (last 2 weeks) for the Google and Microsoft campaigns
        terms = [("go-A01", "google", "canada esim family bundle", 60, 21.0, 4), ("go-A01", "google", "esim canada 20gb", 41, 15.5, 3),
                 ("go-A01", "google", "sim card store near me", 39, 19.0, 0), ("go-A01", "google", "free esim canada", 9, 3.4, 0),
                 ("go-A01", "google", "esim canada", 3, 12.8, 0),
                 ("go-A04", "google", "alps ski pass price", 8, 8.8, 0), ("go-A04", "google", "esim alps ski", 6, 6.0, 1),
                 ("mi-A02", "microsoft", "canada sim card family", 30, 13.4, 1), ("mi-A02", "microsoft", "phone carrier customer service", 5, 2.4, 0)]
        for cid, plat, term, ck, sp, conv in terms:
            con.execute("insert into search_terms values(?,?,?,?,?,?,?,?,?)", (clock.add_days(d0, -3), plat, cid, term, ck, ck * 15, sp, conv,
                                                                            cid.split("-")[1]))
        con.execute("insert into keywords values('google','go-A01','family','canada family esim','phrase','enabled',30,80,5)")
        con.execute("insert into keywords values('google','go-A01','family','esim for family trip canada','broad','enabled',8,20,0)")
        con.execute("insert into keywords values('microsoft','mi-A02','pack','canada esim 5 line','exact','enabled',26,60,0)")
        con.execute("insert into negatives values('google','go-A01','','trip','broad','campaign')")
        # geo: Meta Japan group trip leaks into the audience network
        for i in range(5):
            date = clock.add_days(d0, -i - 1)
            con.execute("insert into geo_spend values(?,?,?,?,?,?)", (date, "me-A03", "US", "feed", 2.6, 10))
            con.execute("insert into geo_spend values(?,?,?,?,?,?)", (date, "me-A03", "US", "audience_network", 1.1, 12))
        for f, kind in (("spend", "api"), ("orders", "webhook"), ("lp", "lp"), ("search_terms", "csv")):
            freshness.mark(con, f, kind)
    save(con, {"general": {"adapter": "demo"}})
    ledger.sync_holds(con)
    if not memory.list_all(con):
        memory.add(con, {"hypothesis": "Broad travel interests on Meta find Japan group buyers", "cell": "A03", "play": "Japan group trip",
                         "angle": "group trip savings", "geo": "US", "offer": "BUNDLE4", "start": clock.add_days(d0, -40),
                         "end": clock.add_days(d0, -30), "spend": 41, "sales": 0, "decision": "killed", "tags": "meta,broad"})
        memory.add(con, {"hypothesis": "Exact-intent Canada family searches convert at 3%+", "cell": "A01", "play": "Canada family bundle",
                         "angle": "four lines, one price", "geo": "CA", "offer": "BUNDLE4", "start": clock.add_days(d0, -9), "decision": "running",
                         "tags": "google,search"})
        memory.add(con, {"hypothesis": "Ski clubs refer Alps ski buyers on commission", "cell": "", "play": "Alps ski week",
                         "angle": "ski club partner", "geo": "CH", "offer": "POWDER 5%", "start": clock.add_days(d0, -20),
                         "decision": "running", "tags": "partner"})
    demo_batch(con)
    return {"cells": len(CELLS), "orders": con.execute("select count(*) n from order_events").fetchone()["n"]}
