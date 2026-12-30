"""Loss contracts for scale decisions (v0.3).

Before a budget goes up, the scale card states how much money the step may lose and what undoes it:

    weekly budget   W = 7 x today's total active daily budget
    reserved risk   R = risk_share x W                                     (2% by default)
    extra spend     dS = (new - old) x contract_days
    change          dC = (a theta - 1) x dS,  theta ~ posterior Gamma(shape, rate),  a = contribution per sale / cap
    expected shortfall ES = mean of the worst `es_level` (1%) of dC, from a fixed-seed sample

The step is inside the contract when ES >= -R. If it is not, the card offers the largest step that is.
Rollback trigger: the extra budget's share of matured contribution after ads, over the contract days, falls
below -R. When a contract ends, a receipt compares what was predicted with what happened, so Moodison is
scored on its own forecasts.

The realised effect of the extra budget is estimated as (profit after ads in the window) x (new - old) / new:
the share of the window's spend that the step paid for. It is an approximation, stated as one.
"""
from __future__ import annotations

import hashlib
import json

import numpy as np

from . import clock
from .db import one, rows, tx


def _rng(cell: str, seed: int) -> np.random.Generator:
    return np.random.default_rng(int(hashlib.sha256(f"{seed}|{cell}".encode()).hexdigest()[:8], 16))


def weekly_budget(ctx) -> float:
    from .safety import is_active
    return 7.0 * sum((c["daily_budget"] or 0.0) for c in ctx.campaigns if c["cell"] and is_active(c["status"]))


def quote(ctx, cell: str, d: dict, old: float, new: float) -> dict:
    """The loss contract for raising a cell from `old` to `new` per day. Deterministic for the same data."""
    S = ctx.s["bayes-scale"]
    days = int(S["contract_days"])
    R = round(S["risk_share"] * weekly_budget(ctx), 2)
    cap = d.get("cap") or (ctx.cells.get(cell) or {}).get("cpa_cap") or 1.0
    a = max(d.get("contribution_per_sale") or 0.0, 0.0) / cap
    th = _rng(cell, S["seed"]).gamma(max(d.get("shape") or 1e-6, 1e-6), 1.0 / max(d.get("rate") or 1e-6, 1e-9), int(S["draws"]))
    per_dollar = a * th - 1.0                            # profit per extra ad dollar
    tail = np.sort(per_dollar)[: max(int(len(th) * S["es_level"]), 1)]
    es_pd, p50_pd = float(tail.mean()), float(np.median(per_dollar))
    dS = max(new - old, 0.0) * days
    es, p50 = es_pd * dS, p50_pd * dS
    ok = es >= -R - 1e-9
    safe_new = new
    if not ok:
        safe_new = old + (R / max(-es_pd, 1e-9)) / days if es_pd < 0 else new
        safe_new = max(old, min(new, int(safe_new * 100) / 100))
    return {"old_budget": round(old, 2), "new_budget": round(new, 2), "safe_budget": round(safe_new, 2), "days": days,
            "risk_r": R, "es": round(es, 2), "p50": round(p50, 2), "ok": bool(ok), "es_level": S["es_level"],
            "rollback": f"the step's share of matured profit after ads over {days} days falls below -${R:.2f}"}


def open_contract(con, proposal: dict, s: dict) -> int | None:
    """Record a loss contract when an allocator increase was carried out."""
    from .checks.base import Ctx
    from .portfolio import decisions
    c = one(con, "select * from campaigns where id=?", (proposal["campaign_id"],)) or {}
    cell = c.get("cell")
    if not cell:
        return None
    ctx = Ctx(con, s)
    d = decisions(ctx).get(cell) or {}
    before = json.loads(proposal["before"] or "{}")
    params = json.loads(proposal["params"] or "{}")
    old, new = float(before.get("daily_budget") or 0.0), float(params.get("daily_budget") or 0.0)
    q = quote(ctx, cell, d, old, new)
    start = ctx.today
    with tx(con):
        cur = con.execute("insert or ignore into loss_contracts(proposal_id, cell, campaign_id, old_budget, new_budget, risk_r,"
                          " predicted_p50, predicted_es, start, until, created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
                          (proposal["id"], cell, proposal["campaign_id"], old, new, q["risk_r"], q["p50"], q["es"], start,
                           clock.add_days(start, q["days"]), clock.iso()))
    return cur.lastrowid


def realised(ctx, k: dict) -> tuple[float, bool]:
    """(estimated effect of the step so far, whether the whole window has matured)."""
    mu = ctx.matured_until()
    end = min(k["until"], mu)
    r = one(ctx.con, "select coalesce(sum(ads_contribution - spend), 0) p from cell_day where cell=? and date>=? and date<=?",
            (k["cell"], k["start"], end))
    share = (k["new_budget"] - k["old_budget"]) / k["new_budget"] if k["new_budget"] else 0.0
    return round(float(r["p"]) * share, 2), mu >= k["until"]


def settle(ctx) -> list[dict]:
    """Check every open contract: breached ones need a rollback; finished ones get a receipt."""
    out = []
    for k in rows(ctx.con, "select * from loss_contracts where status='open'"):
        val, done = realised(ctx, k)
        breached = val < -k["risk_r"]
        if done or breached:
            receipt = {"predicted_p50": k["predicted_p50"], "predicted_es": k["predicted_es"], "realised": val,
                       "risk_r": k["risk_r"], "inside_contract": not breached,
                       "inside_prediction_band": k["predicted_es"] <= val}
            ctx.con.execute("update loss_contracts set status=?, realised=?, receipt=?, settled_at=? where id=?",
                            ("breached" if breached else "kept", val, json.dumps(receipt), clock.iso(), k["id"]))
            out.append({**k, "status": "breached" if breached else "kept", "realised": val, "receipt": receipt})
    return out


def receipts(con, limit: int = 20) -> list[dict]:
    out = []
    for r in rows(con, "select * from loss_contracts order by id desc limit ?", (limit,)):
        r["receipt"] = json.loads(r["receipt"]) if r["receipt"] else None
        out.append(r)
    return out
