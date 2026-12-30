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


class AllocationError(AssertionError):
    """An allocator invariant broke. Raised instead of returning a plan that spends more than allowed."""


def waterfill(w: np.ndarray, L: np.ndarray, U: np.ndarray, B: float, iters: int = 100) -> np.ndarray:
    """x = clip(nu * w, L, U) with sum(x) = B, or sum(U) if B is more than the capacity.

    v0.3: when B < sum(L) the floors do not all fit. The best-weighted prefix whose complete floors fit is
    funded at its floors and the rest get 0, so sum(x) <= B always holds (a cell is never funded below
    its floor, which is the network minimum).
    """
    if not len(w):
        return np.zeros(0)
    if B < L.sum() - 1e-9:
        x = np.zeros(len(w))
        order = np.argsort(-w, kind="stable")
        fit = np.cumsum(L[order]) <= B + 1e-9
        x[order[fit]] = L[order[fit]]
        return x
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
    x = np.clip(lo * w, L, U)                 # lo keeps sum <= B; bisection leaves at most a hair unspent
    return x


def check_invariants(x, L, U, B, groups=None, tol: float = 1e-6) -> None:
    """Raise AllocationError unless: sum(x) <= B, every group <= its cap, x in {0} or [L, U]."""
    if x.sum() > B + tol:
        raise AllocationError(f"allocated {x.sum():.2f} > budget {B:.2f}")
    if np.any(x > U + tol):
        raise AllocationError("a cell is above its ceiling")
    if np.any((x > 0) & (x < L - 0.01)):
        raise AllocationError("a cell is funded below its floor")
    for name, (idx, cap) in (groups or {}).items():
        if x[np.asarray(idx)].sum() > cap + tol:
            raise AllocationError(f"group {name} over its cap")


def allocate(shape, rate, contrib, cap, L, U, B: float, *, exposure=None, explore_share=0.10, explore_exposure=2.0,
             groups: dict | None = None, rng=None) -> dict:
    """Core allocator on arrays. Returns {"x", "admitted", "explore", "value", "leftover", "explore_spend"}.

    groups: {name: (index_array, cap)} extra caps on sums of x (e.g. one network or ad account).
    Exploration (thin cells at their floor) never takes more than explore_share x B, including cells funded
    late in step 3b; every thin cell that gets money is reported as exploring (v0.3).
    """
    rng = rng or np.random.default_rng(7)
    shape, rate, contrib, cap = (np.asarray(a, dtype=float) for a in (shape, rate, contrib, cap))
    L, U = np.asarray(L, dtype=float), np.asarray(U, dtype=float)
    B = max(float(B), 0.0)
    n = len(shape)
    x = np.zeros(n)
    feasible = L <= U + 1e-9
    theta = rng.gamma(np.maximum(shape, 1e-9), 1.0 / np.maximum(rate, 1e-12))
    v = theta * contrib / np.maximum(cap, 1e-9) - 1.0
    thin_all = (np.asarray(exposure) < explore_exposure) if exposure is not None else np.zeros(n, dtype=bool)
    explore_budget = B * explore_share if exposure is not None else 0.0
    # 1. admission, best draw first, while floors fit
    order = np.argsort(-v, kind="stable")
    cand = order[(v[order] > 0) & feasible[order]]
    floors = np.cumsum(L[cand])
    main_budget = B - explore_budget
    admitted = np.zeros(n, dtype=bool)
    admitted[cand[floors <= main_budget + 1e-9]] = True
    # 2. exploration reserve for thin cells, at their floor
    explore = np.zeros(n, dtype=bool)
    if exposure is not None:
        thin = feasible & ~admitted & thin_all
        optimistic = rng.gamma(np.maximum(shape, 1e-9), 1.0 / np.maximum(rate, 1e-12)) * contrib / np.maximum(cap, 1e-9)
        tidx = np.where(thin)[0]
        tidx = tidx[np.argsort(-optimistic[tidx], kind="stable")]
        fit = np.cumsum(L[tidx]) <= explore_budget + 1e-9
        explore[tidx[fit]] = True
        x[explore] = L[explore]
    spent_explore = float(x.sum())
    # 3. water-fill the admitted cells with what is left
    rem = B - spent_explore
    a = np.where(admitted)[0]
    if len(a):
        x[a] = waterfill(np.maximum(v[a], 0) + 1e-6, L[a], U[a], rem)
    # 3b. budget still left (every admitted cell at its ceiling): fund the next cells with a positive draw at their
    # floor, best draw first. Thin cells may join only inside what is left of the exploration reserve.
    left = B - x.sum()
    if left > 0:
        rest = order[feasible[order] & (x[order] == 0) & (v[order] > 0) & ~thin_all[order]]
        fitr = np.cumsum(L[rest]) <= left + 1e-9
        x[rest[fitr]] = L[rest[fitr]]
        left = B - x.sum()
        room = min(left, explore_budget - spent_explore)
        if exposure is not None and room > 0:
            rest = order[feasible[order] & (x[order] == 0) & thin_all[order]]
            fitr = np.cumsum(L[rest]) <= room + 1e-9
            x[rest[fitr]] = L[rest[fitr]]
            explore[rest[fitr]] = True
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
    # 5. cents, rounded down, then the invariants are asserted (never return a plan that breaks them)
    x = np.floor(x * 100 + 1e-6) / 100
    explore &= x > 0
    check_invariants(x, L, U, B, groups)
    return {"x": x, "admitted": admitted, "explore": explore, "value": v, "leftover": round(float(B - x.sum()), 2),
            "explore_spend": round(float(x[explore].sum()), 2), "explore_budget": round(explore_budget, 2)}


def _fallback_contribution(ctx, full: dict) -> tuple[dict, dict, float | None]:
    """Contribution per sale for cells without their own data: the SKU's contribution before ads, else the
    package's shrunk mean, else the portfolio mean. Never a multiple of the cap (v0.3)."""
    L = ctx.s["ledger"]
    sku = {}
    for r in ctx.q("select * from sku_costs"):
        if r.get("list_price"):
            sku[r["sku"]] = r["list_price"] - r["unit_cost"] - (r["list_price"] * L["fee_pct"] + L["fee_fixed"])
    pk: dict = {}
    for cell, d in full["cells"].items():
        c = ctx.cells.get(cell) or {}
        if d.get("sales") and d.get("contribution_per_sale") is not None:
            pk.setdefault(c.get("pack") or "", []).append(d["contribution_per_sale"])
    pkg = {k: float(np.mean(v)) for k, v in pk.items()}
    allv = [x for v in pk.values() for x in v]
    return sku, pkg, (float(np.mean(allv)) if allv else None)


def headroom(ctx, s: dict) -> dict:
    """Tomorrow's money that the window and channel caps still allow, net of reservations (already inside exposure)."""
    from .safety import exposure
    ex = exposure(ctx.con, s)
    od_max = max(s["exposure-guard"]["overdelivery"].values())
    out = {"window": None, "channels": {}}
    for key, e in ex["levels"].items():
        if key.startswith("window:"):
            out["window"] = max(e["cap"] - e["exposure"], 0.0) / od_max
        elif key.startswith("channel:"):
            out["channels"][key.split(":")[-1]] = max(e["cap"] - e["exposure"], 0.0) / od_max
    return out


def plan(ctx, budget: float, s: dict | None = None) -> dict:
    """Tomorrow's daily budget per cell from the portfolio posterior. Recommendations only.

    v0.3: the allocator is the single source of target budgets (bayes-scale is evidence only). The budget is
    capped by what the cash window and channel caps still allow, net of reserved increases; paused cells
    and cells whose contribution per sale is zero or negative get nothing.
    """
    from .portfolio import analyse
    from .safety import is_active, overdelivery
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
    hr = headroom(ctx, s)
    asked = float(budget)
    limited_by = None
    if hr["window"] is not None and hr["window"] < budget:
        budget, limited_by = hr["window"], "window"
    sku_c, pkg_c, glob_c = _fallback_contribution(ctx, full)
    ids, sh, rt, co, cp, L, U, E, b0, net = [], [], [], [], [], [], [], [], [], []
    skipped = []
    kappa = fit.get("kappa", s["pooling"]["kappa"])
    base = fit.get("base_theta", s["pooling"]["base_rate"])
    for cell, c in ctx.cells.items():
        if not c.get("cpa_cap") or c.get("state") in ("retired", "retiring"):
            continue
        d = full["cells"].get(cell)
        if d and d["decision"] in ("kill", "budget_exhausted", "inactive"):
            skipped.append({"cell": cell, "why": d["decision"]})
            continue
        cs = [x for x in camps.get(cell, []) if (x["status"] or "") not in ("removed",)]
        if cs and not any(is_active(x["status"]) for x in cs):
            skipped.append({"cell": cell, "why": "paused"})
            continue                                   # paused by a person or a kill: the allocator does not revive it
        if d and d.get("sales"):
            contrib = d.get("contribution_per_sale")
        else:
            contrib = sku_c.get(c.get("sku") or "") or pkg_c.get(c.get("pack") or "") or glob_c
        if contrib is None or contrib <= 0:
            skipped.append({"cell": cell, "why": "no positive contribution per sale"})
            continue
        plat = c.get("network") or (cs[0]["platform"] if cs else "")
        cur = sum(x["daily_budget"] or 0 for x in cs if is_active(x["status"]))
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
        co.append(contrib)
        cp.append(c["cpa_cap"])
        L.append(lo)
        U.append(hi)
        E.append((d["matured_spend"] / c["cpa_cap"]) if d else 0.0)
        b0.append(cur)
        net.append(plat)
    if not ids:
        return {"budget": round(budget, 2), "asked": round(asked, 2), "cells": [], "leftover": round(budget, 2), "staged_moves": 0,
                "skipped": skipped, "limited_by": limited_by}
    groups = {}
    netarr = np.array(net, dtype=object)
    for g in set(net):
        caps = [x for x in (limits.get(g, {}).get("max_daily"), hr["channels"].get(g)) if x is not None]
        if caps:
            groups[g] = (np.where(netarr == g)[0], float(min(caps)))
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
    return {"budget": round(budget, 2), "asked": round(asked, 2), "limited_by": limited_by,
            "allocated": round(float(r["x"].sum()), 2), "leftover": r["leftover"],
            "cells": out, "staged_moves": sum(o["stage"] for o in out), "exploring": int(r["explore"].sum()),
            "explore_spend": r["explore_spend"], "explore_budget": r["explore_budget"],
            "exploiting": int(r["admitted"].sum()), "skipped": skipped}


def stage(con, adapter, p: dict, s: dict) -> list[dict]:
    """Stage the plan's moves as proposals (check "allocator"). Increases still need a person; cuts may be
    approved like any other. One proposal per cell, on its largest active campaign."""
    from . import safety
    from .db import rows
    out = []
    for o in p["cells"]:
        if not o["stage"]:
            continue
        cs = [c for c in rows(con, "select * from campaigns where cell=?", (o["cell"],)) if safety.is_active(c["status"])]
        if not cs:
            continue
        top = max(cs, key=lambda c: c["daily_budget"] or 0)
        others = sum(c["daily_budget"] or 0 for c in cs) - (top["daily_budget"] or 0)
        new = round(max(o["recommended"] - others, 0.0), 2)
        if new <= 0:
            res = safety.propose(con, adapter, action="pause", campaign_id=top["id"], reason=f"allocator: {o['cell']} gets $0 tomorrow",
                                 check_id="allocator", kind="performance", platform=top["platform"], target=top["name"], s=s)
        else:
            res = safety.propose(con, adapter, action="set_budget", campaign_id=top["id"], params={"daily_budget": new},
                                 reason=f"allocator: {o['cell']} ${o['current']:.2f} -> ${o['recommended']:.2f}/day ({o['role']})",
                                 check_id="allocator", kind="performance", platform=top["platform"], target=top["name"], s=s)
        out.append(res)
    return out
