"""Constrained Thompson-sampling allocator across cells: how much should each penny campaign get tomorrow?

Recommendations only. Raising a budget stays a human decision; the plan is staged as proposals only for
moves of at least `stage_threshold` (10%), and every one still goes through the safety kernel.

For each cell i, one Thompson draw from the portfolio posterior (see portfolio.py):
    theta_i ~ Gamma(shape_i, rate_i)              sales per cap of spend
    v_i     = theta_i * c_i / cap_i - 1           profit per ad dollar (c_i = contribution per sale)
Bounds per cell:
    L_i = max(floor, network minimum daily budget)                       ($5 default)
    U_i = min(ceiling, cell daily cap / overdelivery, (1 + step_up) * current budget for live cells)
Steps:
1. Admission: cells with v_i > 0, best first, while their floors fit in the budget.
2. Exploration: up to `explore_share` of the budget funds thin cells (exposure < explore_exposure caps)
   at their floor, ordered by an optimistic draw. This is how a new cell gets its first few caps.
3. Water-filling: x_i = clip(nu * w_i, L_i, U_i) with w_i = max(v_i, 0) + 1e-6, nu found by bisection so
   that sum x = remaining budget. If every admitted cell sits at U, the remaining cells get their floor,
   best draw first; whatever still does not fit is reported as leftover.
4. Group caps (per network, per ad account): any group over its cap is scaled down toward its floors.
5. Cents are rounded down, so the total never exceeds the budget.
Decreases are never limited (cutting is always safe); increases are limited by U.
Everything is numpy-vectorised: 50,000 cells take a few milliseconds per draw.
"""
from __future__ import annotations

import numpy as np


def waterfill(w: np.ndarray, L: np.ndarray, U: np.ndarray, B: float, iters: int = 100) -> np.ndarray:
    """x = clip(nu * w, L, U) with sum(x) = B (or sum(U) if B is more than the capacity, sum(L) if less)."""
    if not len(w):
        return np.zeros(0)
    if B <= L.sum():
        return L.copy()
    if B >= U.sum():
        return U.copy()
    lo, hi = 0.0, 1.0
    while np.clip(hi * w, L, U).sum() < B:
        hi *= 2
        if hi > 1e18:
            break
    for _ in range(iters):
        mid = (lo + hi) / 2
        if np.clip(mid * w, L, U).sum() < B:
            lo = mid
        else:
            hi = mid
    return np.clip(hi * w, L, U)


def allocate(shape, rate, contrib, cap, L, U, B: float, *, exposure=None, explore_share=0.10, explore_exposure=2.0,
             groups: dict | None = None, rng=None) -> dict:
    """Core allocator on arrays. Returns {"x", "admitted", "explore", "value", "leftover"}.

    groups: {name: (index_array, cap)} extra caps on sums of x (e.g. one network or ad account).
    """
    rng = rng or np.random.default_rng(7)
    shape, rate, contrib, cap = (np.asarray(a, dtype=float) for a in (shape, rate, contrib, cap))
    L, U = np.asarray(L, dtype=float), np.asarray(U, dtype=float)
    n = len(shape)
    x = np.zeros(n)
    feasible = L <= U + 1e-9
    theta = rng.gamma(np.maximum(shape, 1e-9), 1.0 / np.maximum(rate, 1e-12))
    v = theta * contrib / np.maximum(cap, 1e-9) - 1.0
    # 1. admission, best draw first, while floors fit
    order = np.argsort(-v, kind="stable")
    cand = order[(v[order] > 0) & feasible[order]]
    floors = np.cumsum(L[cand])
    main_budget = B * (1 - explore_share) if exposure is not None else B
    admitted = np.zeros(n, dtype=bool)
    admitted[cand[floors <= main_budget]] = True
    # 2. exploration reserve for thin cells, at their floor
    explore = np.zeros(n, dtype=bool)
    reserve = B - L[admitted].sum() if exposure is None else B * explore_share
    if exposure is not None:
        thin = feasible & ~admitted & (np.asarray(exposure) < explore_exposure)
        optimistic = rng.gamma(np.maximum(shape, 1e-9), 1.0 / np.maximum(rate, 1e-12)) * contrib / np.maximum(cap, 1e-9)
        tidx = np.where(thin)[0]
        tidx = tidx[np.argsort(-optimistic[tidx], kind="stable")]
        fit = np.cumsum(L[tidx]) <= reserve
        explore[tidx[fit]] = True
        x[explore] = L[explore]
    spent_explore = x.sum()
    # 3. water-fill the admitted cells with what is left
    rem = B - spent_explore
    a = np.where(admitted)[0]
    if len(a):
        x[a] = waterfill(np.maximum(v[a], 0) + 1e-6, L[a], U[a], rem)
    # 3b. budget still left (every admitted cell at its ceiling): fund the next cells at their floor, best draw first
    left = B - x.sum()
    if left > 0:
        # only cells whose draw is positive, or that are still too thin to judge; never a cell the draw calls a loser
        hopeful = (v > 0) | (np.asarray(exposure) < explore_exposure) if exposure is not None else (v > 0)
        rest = order[feasible[order] & (x[order] == 0) & hopeful[order]]
        fitr = np.cumsum(L[rest]) <= left
        x[rest[fitr]] = L[rest[fitr]]
    # 4. group caps: scale the part above the floors down until every group fits
    for _ in range(5):
        over = False
        for idx, gcap in (groups or {}).values():
            idx = np.asarray(idx)
            tot = x[idx].sum()
            if tot > gcap + 1e-9:
                over = True
                on = idx[x[idx] > 0]
                base = L[on].sum()
                if base >= gcap:            # even the floors do not fit: drop the weakest cells
                    keep = on[np.argsort(-v[on], kind="stable")]
                    fitk = np.cumsum(L[keep]) <= gcap
                    x[keep[~fitk]] = 0.0
                    x[keep[fitk]] = L[keep[fitk]]
                else:
                    extra = x[on] - L[on]
                    x[on] = L[on] + extra * (gcap - base) / max(extra.sum(), 1e-12)
        if not over:
            break
    # 5. cents, rounded down
    x = np.floor(x * 100 + 1e-6) / 100
    return {"x": x, "admitted": admitted, "explore": explore, "value": v, "leftover": round(float(B - x.sum()), 2)}


def plan(ctx, budget: float, s: dict | None = None) -> dict:
    """Tomorrow's daily budget per cell from the portfolio posterior. Recommendations only."""
    from .portfolio import analyse
    from .safety import overdelivery
    s = s or ctx.s
    A = s["allocator"]
    full = ctx._cache.get("portfolio_full") or analyse(ctx)
    ctx._cache["portfolio_full"] = full
    fit = full["fit"]
    camps: dict = {}
    for c in ctx.campaigns:
        if c["cell"]:
            camps.setdefault(c["cell"], []).append(c)
    limits = {r["network"]: r for r in ctx.q("select * from network_limits")}
    ids, sh, rt, co, cp, L, U, E, b0, net = [], [], [], [], [], [], [], [], [], []
    kappa = fit.get("kappa", s["pooling"]["kappa"])
    base = fit.get("base_theta", s["pooling"]["base_rate"])
    for cell, c in ctx.cells.items():
        if not c.get("cpa_cap") or c.get("state") in ("retired", "retiring"):
            continue
        d = full["cells"].get(cell)
        if d and d["decision"] in ("kill", "budget_exhausted"):
            continue
        cs = [x for x in camps.get(cell, []) if (x["status"] or "") not in ("removed",)]
        plat = c.get("network") or (cs[0]["platform"] if cs else "")
        cur = sum(x["daily_budget"] or 0 for x in cs if (x["status"] or "") in ("active", "enabled", ""))
        od = overdelivery(plat, s)
        lim = limits.get(plat) or {}
        lo = max(A["floor"], lim.get("min_daily") or 0)
        hi = A["ceiling"]
        if c.get("daily_cap"):
            hi = min(hi, c["daily_cap"] / od)
        if cur > 0:
            hi = min(hi, max(cur * (1 + A["step_up"]), lo))
        if d and d["decision"] == "holdout":
            hi = lo
        ids.append(cell)
        sh.append(d["shape"] if d else kappa)
        rt.append(d["rate"] if d else kappa / max(base, 1e-9))
        co.append(d["contribution_per_sale"] if d and d.get("contribution_per_sale") else c["cpa_cap"] * 1.5)
        cp.append(c["cpa_cap"])
        L.append(lo)
        U.append(hi)
        E.append((d["spend"] / c["cpa_cap"]) if d else 0.0)
        b0.append(cur)
        net.append(plat)
    if not ids:
        return {"budget": budget, "cells": [], "leftover": budget, "staged_moves": 0}
    groups = {}
    netarr = np.array(net, dtype=object)
    for g in set(net):
        acc = limits.get(g, {}).get("max_daily")
        if acc:
            groups[g] = (np.where(netarr == g)[0], float(acc))
    r = allocate(sh, rt, co, cp, L, U, budget, exposure=np.array(E), explore_share=A["explore_share"],
                 explore_exposure=A["explore_exposure"], groups=groups, rng=np.random.default_rng(A["seed"]))
    out = []
    for i, cell in enumerate(ids):
        x = float(r["x"][i])
        move = (x - b0[i]) / b0[i] if b0[i] else (1.0 if x else 0.0)
        out.append({"cell": cell, "network": net[i], "current": round(b0[i], 2), "recommended": round(x, 2),
                    "floor": round(L[i], 2), "ceiling": round(U[i], 2), "value_draw": round(float(r["value"][i]), 3),
                    "role": "infeasible" if L[i] > U[i] + 1e-9 else "explore" if r["explore"][i] else
                    "exploit" if r["admitted"][i] else "floor" if x > 0 else "idle",
                    "stage": abs(move) >= A["stage_threshold"] and (x > 0 or b0[i] > 0)})
    out.sort(key=lambda o: -o["recommended"])
    return {"budget": round(budget, 2), "allocated": round(float(r["x"].sum()), 2), "leftover": r["leftover"],
            "cells": out, "staged_moves": sum(o["stage"] for o in out), "exploring": int(r["explore"].sum()),
            "exploiting": int(r["admitted"].sum())}
