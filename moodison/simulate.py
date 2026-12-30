"""What-if simulator: how might a proposed plan of daily budgets play out, compared with leaving things as they are?

For each of `paths` simulated futures (default 1000) over `horizon_days` (default 28):

1. Draw each cell's sales rate θ (sales per CPA cap of spend) from its portfolio posterior Gamma(shape, rate),
   times one shared market factor g ~ Gamma(m, m) (mean 1) so that cells move together in a bad month.
2. Each day each cell spends budget × u, where u ~ Normal(1, delivery_sd) clipped to [0, overdelivery], and on
   `overdelivery_day_p` of days u equals the network's overdelivery factor (a 2x Google day).
3. Sales ~ Poisson(θ · g · spend / cap); refunds ~ Binomial(sales, refund_rate). A refunded order loses its
   contribution and costs `refund_cost_share` of it (the eSIM was issued).
4. Sales from the last `lag` days are not yet reported at the horizon (P90 purchase lag): the observed figure
   is what the ledger will show on the last day; the final figure includes them.

The guard is modelled: spend is clipped at each cell's daily cap and what its total cap has left, and
scaled down to what the channel and cash-window caps allow. P(guard steps in) (`p_cap_breach`) is the share of paths where the
plan, left alone, would have crossed a cap on some day, so the guard had to step in; the first cap that
would have broken is reported. Contribution figures are with the guard in place.

Both arms use the same θ, market factor and delivery noise (common random numbers), so the difference
between them is mostly the plan, not luck. Outputs per arm: P5/P50/P95 contribution after ads, P(guard steps in) with a breakdown by cap (`p_by_cap`:
cell daily cap, cell total cap, channel cap, cash window), and for the plan: P(plan beats status quo)
and the expected regret E[max(status quo - plan, 0)] in dollars.

Deterministic for a given seed; it never changes anything.
"""
from __future__ import annotations

import math

import numpy as np


def _inputs(ctx, plan: dict | None, budget: float | None):
    from . import cellalloc, ledger
    from .portfolio import analyse
    from .safety import exposure, is_active, overdelivery
    s = ctx.s
    full = ctx._cache.get("portfolio_full") or analyse(ctx)
    ctx._cache["portfolio_full"] = full
    sq, plat = {}, {}
    for c in ctx.campaigns:
        if c["cell"] and is_active(c["status"]):
            sq[c["cell"]] = sq.get(c["cell"], 0.0) + float(c["daily_budget"] or 0.0)
            plat.setdefault(c["cell"], c["platform"])
    if plan is None:
        b = budget if budget is not None else sum(sq.values())
        p = cellalloc.plan(ctx, b)
        plan = {c: (0.0 if (full["cells"].get(c) or {}).get("decision") == "kill" else b_) for c, b_ in sq.items()}
        for r in p["cells"]:
            plan[r["cell"]] = r["recommended"]
    life = {r["cell"]: r["spend"] for r in ledger.cell_rollup(ctx.con)}
    ex = exposure(ctx.con, s)
    win = next((max(e["cap"] - e["exposure"], 0.0) for k, e in ex["levels"].items() if k.startswith("window:")), None)
    chan = {k.split(":")[-1]: max(e["cap"] - e["exposure"], 0.0) for k, e in ex["levels"].items() if k.startswith("channel:")}
    cells = sorted(set(plan) | set(sq))
    rows_ = []
    for c in cells:
        d = full["cells"].get(c)
        meta = ctx.cells.get(c) or {}
        if not d or not meta.get("cpa_cap"):
            continue
        total_left = (meta.get("total_cap") or math.inf) - (life.get(c) or 0.0)
        rows_.append({"cell": c, "shape": d["shape"], "rate": d["rate"], "c": d["contribution_per_sale"] or 0.0,
                      "cap": meta["cpa_cap"], "daily_cap": meta.get("daily_cap") or math.inf, "total_left": max(total_left, 0.0),
                      "platform": plat.get(c, meta.get("network") or ""), "od": overdelivery(plat.get(c), s),
                      "plan": float(plan.get(c, 0.0)), "sq": float(sq.get(c, 0.0))})
    return rows_, win, chan, ctx.lag_hours


def _arm(rng_seed, R, theta, g, U, which, H, lag_days, S, win, chan):
    rng = np.random.default_rng(rng_seed)
    N, n = theta.shape
    bud = np.array([r[which] for r in R])
    cap = np.array([r["cap"] for r in R])
    c = np.array([r["c"] for r in R])
    dcap = np.array([r["daily_cap"] for r in R])
    tleft = np.array([r["total_left"] for r in R])
    spend_tot = np.zeros((N, n))
    sales_tot = np.zeros((N, n))
    sales_seen = np.zeros((N, n))
    breach = np.zeros(N, dtype=bool)
    by_cap = {k: np.zeros(N, dtype=bool) for k in ("cell daily cap", "cell total cap", "channel cap", "cash window")}
    first = np.full(N, "", dtype=object)
    plats = [r["platform"] for r in R]
    for day in range(H):
        raw = bud[None, :] * U[day]
        # what would cross a cap if nobody stepped in
        over_daily = (raw > dcap[None, :] + 1e-9).any(axis=1)
        over_total = (spend_tot + raw > tleft[None, :] + 1e-9).any(axis=1)
        # the guard steps in: clip at the daily cap and at what the total cap has left
        sp = np.minimum(np.minimum(raw, dcap[None, :]), np.maximum(tleft[None, :] - spend_tot, 0.0))
        over_chan = np.zeros(N, dtype=bool)
        for ch, left in chan.items():
            idx = [i for i, p in enumerate(plats) if p == ch]
            if idx:
                have = spend_tot[:, idx].sum(axis=1)
                want = sp[:, idx].sum(axis=1)
                hit = have + want > left + 1e-9
                over_chan |= hit
                f = np.where(want > 0, np.clip((left - have) / np.maximum(want, 1e-12), 0.0, 1.0), 1.0)
                sp[:, idx] *= f[:, None]
        over_win = np.zeros(N, dtype=bool)
        if win is not None:
            have, want = spend_tot.sum(axis=1), sp.sum(axis=1)
            over_win = have + want > win + 1e-9
            sp *= np.where(want > 0, np.clip((win - have) / np.maximum(want, 1e-12), 0.0, 1.0), 1.0)[:, None]
        spend_tot += sp
        k = rng.poisson(theta * g[:, None] * sp / cap[None, :])
        sales_tot += k
        if day < H - lag_days:
            sales_seen += k
        for name, m in (("cell daily cap", over_daily), ("cell total cap", over_total), ("channel cap", over_chan),
                        ("cash window", over_win)):
            new = m & ~breach
            first[new] = name
            breach |= m
            by_cap[name] |= m
    refunds = rng.binomial(sales_tot.astype(np.int64), S["refund_rate"])
    contrib = ((sales_tot - refunds) * c[None, :] - refunds * S["refund_cost_share"] * c[None, :] - spend_tot).sum(axis=1)
    seen = (sales_seen * c[None, :] - spend_tot).sum(axis=1)
    return contrib, seen, breach, first, spend_tot.sum(axis=1), {k: round(float(v.mean()), 4) for k, v in by_cap.items()}


def _pct(x):
    return {"p5": round(float(np.percentile(x, 5)), 2), "p50": round(float(np.percentile(x, 50)), 2),
            "p95": round(float(np.percentile(x, 95)), 2), "mean": round(float(x.mean()), 2)}


def simulate(ctx, plan: dict | None = None, budget: float | None = None, horizon: int | None = None,
             paths: int | None = None, seed: int | None = None) -> dict:
    S = ctx.s["simulate"]
    H = int(horizon or S["horizon_days"])
    R, win, chan, lag_h = _inputs(ctx, plan, budget)
    n = len(R)
    if not n:
        return {"cells": 0, "error": "no cell with a cap and a posterior"}
    N = int(paths or S["paths"])
    N = max(50, min(N, int(S["max_matrix"] // max(n * 4, 1))))
    rng = np.random.default_rng(int(seed if seed is not None else S["seed"]))
    shape = np.array([r["shape"] for r in R]); rate = np.array([r["rate"] for r in R])
    theta = rng.gamma(shape[None, :], 1.0 / rate[None, :], size=(N, n))
    m = float(S["market_shape"])
    g = rng.gamma(m, 1.0 / m, size=N)
    od = np.array([r["od"] for r in R])
    U = []
    for _ in range(H):
        u = np.clip(rng.normal(1.0, S["delivery_sd"], size=(N, n)), 0.0, od[None, :])
        spike = rng.random((N, n)) < S["overdelivery_day_p"]
        U.append(np.where(spike, od[None, :], u))
    lag_days = max(0, math.ceil(lag_h / 24))
    arms = {}
    sub = int(rng.integers(1 << 30))
    for which in ("sq", "plan"):
        contrib, seen, br, first, spent, by_cap = _arm(sub, R, theta, g, U, which, H, lag_days, S, win, chan)
        names = [f for f in first if f]
        top = max(set(names), key=names.count) if names else None
        arms[which] = {"daily_budget": round(sum(r[which] for r in R), 2), "contribution": _pct(contrib),
                       "observed_at_horizon": _pct(seen), "spend": _pct(spent),
                       "p_cap_breach": round(float(br.mean()), 4), "p_by_cap": by_cap, "first_cap_hit": top, "_c": contrib}
    d = arms["plan"]["_c"] - arms["sq"]["_c"]
    for a in arms.values():
        a.pop("_c")
    return {"paths": N, "horizon_days": H, "cells": n, "lag_days_unreported": lag_days, "status_quo": arms["sq"], "plan": arms["plan"],
            "difference": _pct(d), "p_plan_better": round(float((d > 0).mean()), 4),
            "regret_of_plan": round(float(np.maximum(-d, 0).mean()), 2),
            "regret_of_status_quo": round(float(np.maximum(d, 0).mean()), 2),
            "budgets": [{"cell": r["cell"], "status_quo": r["sq"], "plan": r["plan"]} for r in R]}
