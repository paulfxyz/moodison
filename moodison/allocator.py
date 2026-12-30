"""Cross-channel allocator: where should the next dollar go? Recommendations only, never executed.

Every channel (ad networks, partners, creators) is judged on the same unit: profit per acquisition dollar.
For each channel, Thompson sampling draws
    orders per dollar   lambda ~ Gamma(1 + orders, prior_cost + cost)
    contribution/order  c      ~ Normal(mean, sd / sqrt(orders))   (prior: the plan's order contribution)
    profit per dollar   = lambda * c - 1
The share of draws in which a channel is best becomes its target share. Moves are limited to 20% of the
remaining budget per week, and 10% of the budget is kept as an exploration reserve for thin channels.
"""
from __future__ import annotations

import math
import random

from . import ledger
from .db import rows


BUDGETED = ("ads", "creator")   # channels with a budget line (ad spend, creator flat fees)


def _advice(c: dict, p_best: float, sm: list) -> str:
    p_prof = sum(1 for v in sm if v > 0) / len(sm)
    if c["kind"] == "partner":
        return "grow: recruit more like it (pay-on-sale, no budget)" if p_prof >= 0.7 else "keep; check commission rate"
    if p_prof >= 0.8:
        return "add budget"
    if p_prof <= 0.2:
        return "cut budget"
    return "keep exploring"


def _posterior_inputs(ch: dict, prior_contribution: float, prior_cost: float) -> dict:
    n = ch["orders"]
    pre = ch["contribution_before_acquisition"]
    mean = pre / n if n else prior_contribution
    sd = max(abs(mean) * 0.35, 1.0)
    return {"orders": n, "cost": ch["acquisition_cost"], "mean": mean, "se": sd / math.sqrt(max(n, 1)), "prior_cost": prior_cost}


def recommend(con, budget_left: float, current: dict | None = None, draws: int = 4000, seed: int = 7,
              max_move: float = 0.20, reserve: float = 0.10, since: str | None = None) -> dict:
    """`current` maps channel -> planned dollars for the coming week (default: equal split of paid channels)."""
    chans = [c for c in ledger.channel_rollup(con, since) if c["kind"] in ("ads", "partner", "creator")]
    if not chans:
        return {"channels": [], "note": "no channels yet"}
    cells = rows(con, "select cpa_cap from cells")
    cap = sum(c["cpa_cap"] for c in cells) / len(cells) if cells else 15.0
    orders_all = [o for o in ledger.orders(con) if o["refund_share"] < 1]
    prior_c = (sum(o["contribution"] + o["commission"] for o in orders_all) / len(orders_all)) if orders_all else 2 * cap
    rng = random.Random(seed)
    inp = {c["channel"]: _posterior_inputs(c, prior_c, cap) for c in chans}
    wins = {k: 0 for k in inp}
    samples = {k: [] for k in inp}
    for _ in range(draws):
        best, bv = None, -math.inf
        for k, p in inp.items():
            lam = rng.gammavariate(1 + p["orders"], 1 / (p["prior_cost"] + p["cost"]))
            v = lam * rng.gauss(p["mean"], p["se"]) - 1
            samples[k].append(v)
            if v > bv:
                best, bv = k, v
        wins[best] += 1
    # current plan: paid channels share the budget; pay-on-sale channels have no fixed budget
    budgeted = [c["channel"] for c in chans if c["kind"] in BUDGETED]
    if current is None:
        paid = [c["channel"] for c in chans if c["kind"] == "ads"]
        current = {k: (budget_left / len(paid) if k in paid else 0.0) for k in inp}
    total = sum(current.values()) or budget_left
    explore = reserve * total
    movable = max_move * total
    p_best = {k: wins[k] / draws for k in inp}
    pb_budgeted = sum(p_best[k] for k in budgeted) or 1.0
    target_raw = {k: ((total - explore) * p_best[k] / pb_budgeted + explore / len(budgeted)) if k in budgeted else 0.0 for k in inp}
    # limit the total move to `movable`
    delta = {k: target_raw[k] - current.get(k, 0.0) for k in inp}
    advice = {c["channel"]: _advice(c, p_best[c["channel"]], samples[c["channel"]]) for c in chans}
    for k, a in advice.items():   # never move money against the advice shown next to it
        if a == "cut budget":
            delta[k] = min(delta[k], 0.0)
        elif a == "add budget":
            delta[k] = max(delta[k], 0.0)
    gain = sum(d for d in delta.values() if d > 0)
    loss = -sum(d for d in delta.values() if d < 0)
    move = min(movable, gain, loss)   # money added elsewhere must come from somewhere
    up = move / gain if gain else 0.0
    down = move / loss if loss else 0.0
    out = []
    for c in chans:
        k = c["channel"]
        sm = sorted(samples[k])
        rec = current.get(k, 0.0) + delta[k] * (up if delta[k] > 0 else down)
        out.append({"channel": k, "kind": c["kind"], "name": c["name"], "orders": c["orders"], "cost": c["acquisition_cost"],
                    "profit": c["profit"], "p_best": round(p_best[k], 3),
                    "p_profitable": round(sum(1 for v in sm if v > 0) / len(sm), 3),
                    "profit_per_dollar_median": round(sm[len(sm) // 2], 3),
                    "profit_per_dollar_p10": round(sm[len(sm) // 10], 3), "profit_per_dollar_p90": round(sm[9 * len(sm) // 10], 3),
                    "current": round(current.get(k, 0.0), 2), "recommended": round(rec, 2), "change": round(rec - current.get(k, 0.0), 2),
                    "advice": advice[k]})
    out.sort(key=lambda r: -r["p_best"])
    return {"budget_left": round(budget_left, 2), "planned": round(total, 2), "max_move": round(movable, 2),
            "exploration_reserve": round(explore, 2), "channels": out,
            "note": "Recommendations only. Pay-on-sale channels cost nothing until they sell: for them the "
                    "'dollars' are flat fees, outreach effort and commission rates, not a budget line."}
