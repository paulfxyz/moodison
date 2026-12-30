"""Synthetic portfolio benchmark: how long a sweep takes at 10 to 50,000 cells on SQLite.

    moodison --db /tmp/bench.db bench --cells 50000 --days 14

Builds the demo plan, then adds N synthetic cells (4 packages x 40 countries x 5 networks x angles),
one campaign each, `days` of daily metrics, one snapshot today, and about one order per 3 cells.
Times each stage and prints a JSON report. The numbers in docs/scale.md come from this command.
"""
from __future__ import annotations

import datetime as dt
import json
import time

import numpy as np

from . import clock, facts, seed
from .config import load as load_settings
from .db import connect, one

NETS = ("google", "microsoft", "meta", "reddit", "tiktok")
PKGS = (("CA-20G-4L", "ca4", 82.00), ("CA-20G-5L", "ca5", 109.00), ("JP-GRP", "japan", 88.00), ("ALPS-8D", "alps", 44.00))


def populate(con, cells: int, days: int, rng_seed: int = 11) -> dict:
    rng = np.random.default_rng(rng_seed)
    seed.seed(con)
    d0 = clock.today("Europe/Lisbon")
    now = clock.now()
    countries = [f"C{i:02d}" for i in range(40)]
    ids = [f"S{i:06d}" for i in range(cells)]
    pk = rng.integers(0, len(PKGS), cells)
    cc = rng.integers(0, len(countries), cells)
    nt = rng.integers(0, len(NETS), cells)
    ang = rng.integers(0, 12, cells)
    theta = rng.gamma(2.0, 0.35, cells) * np.where(ang % 4 == 0, 1.6, 1.0)     # sales per cap of spend
    cap = rng.uniform(8, 20, cells).round(2)
    budget = rng.uniform(5, 15, cells).round(2)
    con.execute("BEGIN")
    con.executemany("insert into cells(cell, play, country, pack, sku, cpa_cap, daily_cap, window, network, angle, state)"
                    " values(?,?,?,?,?,?,?,?,?,?, 'live')",
                    [(ids[i], f"a{ang[i]}", countries[cc[i]], PKGS[pk[i]][1], PKGS[pk[i]][0], float(cap[i]),
                      float(round(budget[i] * 2.2, 2)), "W1", NETS[nt[i]], f"a{ang[i]}") for i in range(cells)])
    con.executemany("insert into campaigns values(?,?,?,?,?,?,?,?,?,?)",
                    [(f"x-{ids[i]}", NETS[nt[i]], f"acct-{NETS[nt[i]]}-{i % 7}", f"NR_{ids[i]} bench", ids[i], "active",
                      float(budget[i]), "daily", "USD", clock.iso()) for i in range(cells)])
    dm, orders = [], []
    for d in range(days, 0, -1):
        date = clock.add_days(d0, -d)
        sp = (budget * rng.uniform(0.6, 1.1, cells)).round(2)
        ck = rng.poisson(sp / 0.9)
        dm.extend((date, f"x-{ids[i]}", NETS[nt[i]], ids[i], float(sp[i]), int(ck[i] * 15), int(ck[i]), 0.0, None, None)
                  for i in range(cells))
        k = rng.poisson(theta * sp / cap)
        for i in np.nonzero(k)[0]:
            for j in range(int(k[i])):
                oid = f"B-{ids[i]}-{d}-{j}"
                ts = clock.iso(now - dt.timedelta(days=d, hours=2))
                orders.append((oid, "purchase", "", ts, PKGS[pk[i]][0], 1, PKGS[pk[i]][2], 0, 0, PKGS[pk[i]][2], "USD",
                               None, f"click-{oid}", ts, NETS[nt[i]], "cpc", f"NR_{ids[i]} bench", ids[i], None, ts))
    con.executemany("insert into daily_metrics values(?,?,?,?,?,?,?,?,?,?)", dm)
    con.executemany("insert into order_events(order_id, event_type, ref, ts, sku, qty, gross, discount, tax, amount, currency,"
                    " coupon, click_id, click_ts, utm_source, utm_medium, utm_campaign, cell, partner_id, received_at)"
                    " values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", orders)
    frac = clock.day_fraction("Europe/Lisbon")
    con.executemany("insert into snapshots values(?,?,?,?,?,?,?,?,?,?)",
                    [(clock.iso(), d0, f"x-{ids[i]}", "active", float(budget[i]), float(round(budget[i] * frac, 2)), 300, 20, None, None)
                     for i in range(cells)])
    con.execute("COMMIT")
    return {"cells": cells, "daily_rows": len(dm), "orders": len(orders)}


def add_day(con, cells: int) -> int:
    """One more day of metrics and a few orders, to time an incremental refresh."""
    d = clock.add_days(clock.today("Europe/Lisbon"), -0)
    rows_ = [(d, f"x-S{i:06d}", "google", f"S{i:06d}", 3.0, 30, 2, 0.0, None, None) for i in range(cells)]
    con.execute("BEGIN")
    con.executemany("insert or replace into daily_metrics values(?,?,?,?,?,?,?,?,?,?)", rows_)
    con.execute("COMMIT")
    return len(rows_)


def run(path: str, cells: int = 50_000, days: int = 14) -> dict:
    from . import cellalloc, portfolio, rollup
    from .checks.base import Ctx
    from .sweep import run_checks
    con = connect(path)
    for t in ("cells", "campaigns", "daily_metrics", "snapshots", "cell_day", "order_facts", "facts_meta"):
        try:
            con.execute(f"delete from {t}")
        except Exception:  # noqa: BLE001
            pass
    out: dict = {"cells": cells, "days": days}
    t = time.perf_counter()

    def lap(name):
        nonlocal t
        now = time.perf_counter()
        out[name] = round(now - t, 3)
        t = now

    out["data"] = populate(con, cells, days)
    lap("populate_s")
    s = load_settings(con)
    facts.rebuild(con, s)
    lap("facts_rebuild_s")
    facts.refresh(con, s)
    lap("facts_refresh_noop_s")
    add_day(con, cells)
    facts.refresh(con, s)
    lap("facts_refresh_one_day_s")
    ctx = Ctx(con, s)
    full = portfolio.analyse(ctx)
    ctx._cache["portfolio_full"] = full
    lap("portfolio_analyse_s")
    out["portfolio"] = {k: full["fit"][k] for k in ("cells", "kappa", "kills", "scales", "exhausted", "expected_false_kills")}
    p = cellalloc.plan(ctx, float(cells) * 8.0, s)
    lap("allocator_plan_s")
    out["allocator"] = {k: p[k] for k in ("allocated", "leftover", "exploring", "exploiting", "staged_moves")}
    found, status = run_checks(con, s)
    lap("run_checks_s")
    out["findings"] = len(found)
    out["check_errors"] = {k: v[1] for k, v in status.items() if v[0] == "error"}
    for f in found[:20000]:
        con.execute("insert or ignore into findings(key, check_id, severity, campaign_id, cell, title, data, status)"
                    " values(?,?,?,?,?,?,?, 'open')", (f.key, f.check_id, f.severity, f.campaign_id, f.cell, f.title,
                                                       json.dumps(f.data, default=str)))
    t = time.perf_counter()
    r = rollup.build(con)
    lap("rollup_s")
    out["rollup"] = {"cards": len(r["cards"]), "overflow_groups": r["overflow"]["groups"], "unclustered": len(r["unclustered"]),
                     "findings": r["findings"]}
    out["db_mb"] = round(one(con, "select page_count * page_size b from pragma_page_count(), pragma_page_size()")["b"] / 1e6, 1)
    return out
