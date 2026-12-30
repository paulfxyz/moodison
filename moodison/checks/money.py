"""Money checks added by Moodison: contribution, cash exposure, Bayesian kill/scale, click economics,
refunds and partner collisions. These read our own orders, not platform-reported conversions."""
from __future__ import annotations

from .. import clock, stats
from ..safety import exposure
from ..safety import is_active as safety_active
from .base import Ctx, Finding, register


def _sp(ctx):
    return ctx.s["stats"]


@register("contribution-guard", "Contribution guard", feeds=("spend", "orders"), financial=True, action="pause")
def contribution_guard(ctx: Ctx):
    """Cells that lose money after ads, and caps that are higher than an order can pay for."""
    cg = ctx.s["contribution-guard"]
    costs = {r["sku"]: r for r in ctx.q("select * from sku_costs")}
    L = ctx.s["ledger"]
    out = []
    for cell, c in ctx.cells.items():
        cap = c["cpa_cap"]
        # 1. can one order pay for the cap? (list price - SKU cost - fees)
        sku = costs.get(c.get("sku") or "")
        if sku and sku.get("list_price"):
            pre = sku["list_price"] - sku["unit_cost"] - (sku["list_price"] * L["fee_pct"] + L["fee_fixed"])
            if pre <= 0:
                out.append(Finding("contribution-guard", "critical", cell, f"Cell {cell}: each order loses ${-pre:.2f} before any ad cost",
                                   f"{c['pack']}: price ${sku['list_price']:.2f}, cost ${sku['unit_cost']:.2f}. Do not launch.", cell=cell,
                                   data={"pre_ads": round(pre, 2)}))
            elif cap > cg["cap_share_of_contribution"] * pre:
                out.append(Finding("contribution-guard", "warning", f"{cell}:cap", f"Cell {cell}: the ${cap:.0f} cap is {cap / pre:.0%} of order contribution",
                                   f"Contribution before ads ${pre:.2f}. A cap above {cg['cap_share_of_contribution']:.0%} of it leaves little profit, "
                                   f"and none once a commission stacks. Suggested cap: ${cg['cap_share_of_contribution'] * pre:.2f}.",
                                   cell=cell, data={"pre_ads": round(pre, 2), "suggested_cap": round(cg["cap_share_of_contribution"] * pre, 2)}))
        # 2. realised loss after enough matured sales
        n = ctx.cell_numbers(cell)
        profit = n["contribution"] - n["spend"]
        if n["sales"] >= cg["min_sales"] and profit < -cg["loss_caps"] * cap:
            ids = [x["id"] for x in ctx.campaigns_of(cell)]
            out.append(Finding("contribution-guard", "critical", cell, f"Cell {cell} lost ${-profit:.2f} after ads on {n['sales']} sales",
                               f"Contribution ${n['contribution']:.2f} against ${n['spend']:.2f} spend. Loss above {cg['loss_caps']:g}x the cap.",
                               cell=cell, data={"profit": round(profit, 2)},
                               propose={"action": "pause", "campaign_ids": ids, "kind": "performance"} if ids else None))
    return out


def sibling_cut(e: dict, members: dict, min_budget: float) -> dict:
    """Scale every campaign under one cap so the level's worst case fits the cap.

    Headroom H = cap - spent - lag is shared in proportion to what each campaign could still spend:
        b_i' = min(b_i, (spent_i + lag_i + H * poss_i / sum(poss)) / od_i)
    A budget is never raised; a campaign whose new budget is under `min_budget` is paused instead.
    Returns {campaign_id: {"action": "set_budget", "daily_budget": x} | {"action": "pause"}}.
    """
    H = max(e["cap"] - e["spent"] - e["lag"], 0.0)
    tot = sum(m["possible"] for m in members.values())
    out = {}
    for cid, m in members.items():
        b = m["daily_budget"] or 0.0
        share = H * m["possible"] / tot if tot > 0 else 0.0
        nb = (m["spent"] + m["lag"] + share) / m["od"]
        nb = min(b, nb)
        if nb < min_budget:
            out[cid] = {"action": "pause"}
        elif nb < b - 0.005:
            out[cid] = {"action": "set_budget", "daily_budget": float(int(nb * 100) / 100)}   # round down
    return out


def level_members(key: str, ex: dict) -> dict:
    """Active campaigns that count toward one cap level. Uses an index built once per exposure result,
    so 50,000 cell levels cost one pass, not 50,000."""
    idx = ex.get("_members")
    if idx is None:
        idx = {"cell": {}, "platform": {}, "all": {}}
        for cid, m in ex["campaigns"].items():
            if not safety_active(m["status"]):
                continue
            idx["cell"].setdefault(m["cell"], {})[cid] = m
            idx["platform"].setdefault(m["platform"], {})[cid] = m
            idx["all"][cid] = m
        ex["_members"] = idx
    kind, _, rest = key.partition(":")
    if kind in ("cell-day", "cell-total"):
        return dict(idx["cell"].get(rest, {}))
    if kind == "channel":
        return dict(idx["platform"].get(rest.split(":")[-1], {}))
    return dict(idx["all"])


@register("exposure-guard", "Exposure and window cap", feeds=("spend",), financial=True, action="pause")
def exposure_guard(ctx: Ctx):
    """Cash at risk (reported + lag estimate + still possible today + reserved) against every cap level."""
    g = ctx.s["exposure-guard"]
    ex = exposure(ctx.con, ctx.s)
    out = []
    for key, e in ex["levels"].items():
        if not e["share"]:
            continue
        kind, _, rest = key.partition(":")
        members = level_members(key, ex)
        detail = (f"Reported ${e['spent']:.2f} + reporting lag ~${e['lag']:.2f} + still possible today ${e['possible_today']:.2f}"
                  + (f" + reserved ${e['reserved']:.2f}" if e.get("reserved") else "") + f" = ${e['exposure']:.2f} of the ${e['cap']:.2f} cap.")
        if e["share"] >= g["stop"]:
            prop, what = None, ""
            if e["spent"] + e["lag"] >= g["stop"] * e["cap"]:
                # the money is (nearly) spent: stop it
                if members:
                    prop = {"action": "pause", "campaign_ids": sorted(members), "kind": "safety"}
                what = " Stop spend."
            elif members:
                # not spent yet, but the budgets allow it (a network may spend up to od x a daily budget): cut them all
                cuts = sibling_cut(e, members, g["min_budget"])
                if cuts:
                    prop = {"per_campaign": cuts, "kind": "safety"}
                    n_p = sum(1 for c in cuts.values() if c["action"] == "pause")
                    what = f" Cut {len(cuts) - n_p} budget(s)" + (f" and pause {n_p}" if n_p else "") + " so the worst case stays under the cap."
            out.append(Finding("exposure-guard", "critical", key, f"{key}: {e['share']:.0%} of the cash cap is at risk", detail + what,
                               data={k: v for k, v in e.items()}, cell=rest if kind.startswith("cell") else None, propose=prop))
        elif e["share"] >= g["warn"]:
            out.append(Finding("exposure-guard", "warning", key, f"{key}: {e['share']:.0%} of the cash cap is at risk", detail + " Lower budgets.",
                               data=e, cell=rest if kind.startswith("cell") else None))
    return out


@register("bayes-kill", "Bayesian kill", feeds=("spend", "orders"), financial=True, action="pause")
def bayes_kill(ctx: Ctx):
    """Cells whose true CPA is above the cap with high probability (ad sales on matured spend; portfolio
    pooling and false-discovery control when enabled, see docs/statistics.md)."""
    out = []
    for cell, c in ctx.cells.items():
        n = ctx.cell_numbers(cell)
        if not n["spend"]:
            continue
        d = ctx.decide(cell)
        ids = [x["id"] for x in ctx.campaigns_of(cell)]
        if d["decision"] in ("kill", "budget_exhausted") and ids:
            note = ""
            if n["ads_sales"] == 0:
                note = (f" Financial stop, inconclusive: a cell exactly at cap shows no sale at this spend "
                        f"{stats.p_zero_sales(n['matured_spend'], c['cpa_cap']):.0%} of the time. Check unmatched orders and webhook delays first.")
            p_above = d.get("p_cpa_above_cap", 0.0)
            title = (f"Cell {cell}: budget exhausted, no ad sale after {n['matured_spend'] / c['cpa_cap']:.1f} caps"
                     if d["decision"] == "budget_exhausted" else f"Cell {cell}: {p_above:.0%} likely above the ${c['cpa_cap']:.0f} cap")
            out.append(Finding("bayes-kill", "critical", cell, title,
                               f"{n['ads_sales']} ad sale(s) on ${n['matured_spend']:.2f} matured spend (lag P90 {ctx.lag_hours:.0f}h).{note}",
                               cell=cell, data=d, propose={"action": "pause", "campaign_ids": ids, "kind": "performance"}))
        elif d["decision"] == "hold" and ids and "matur" in d.get("reason", ""):
            out.append(Finding("bayes-kill", "warning", cell, f"Cell {cell}: at the kill line, waiting for recent clicks to mature",
                               f"${n['spend']:.2f} spent, ${n['matured_spend']:.2f} matured. Hold budget; decide after the lag.",
                               cell=cell, data=d))
    return out


@register("bayes-scale", "Bayesian scale gate", feeds=("spend", "orders"), action="budget")
def bayes_scale(ctx: Ctx):
    """Cells with enough ad sales, a high chance that true CPA is under the cap and a profit after ads: stage +20%."""
    sp = _sp(ctx)
    out = []
    for cell, c in ctx.cells.items():
        n = ctx.cell_numbers(cell)
        if not n["spend"]:
            continue
        d = ctx.decide(cell)
        if d["decision"] != "scale":
            continue
        camps = [x for x in ctx.campaigns_of(cell) if x["daily_budget"]]
        if not camps:
            continue
        top = max(camps, key=lambda x: x["daily_budget"])
        new = round(top["daily_budget"] * (1 + sp["scale_step"]), 2)
        cpa = n["spend"] / n["ads_sales"] if n["ads_sales"] else 0.0
        out.append(Finding("bayes-scale", "info", cell, f"Cell {cell}: {d.get('p_cpa_below_cap', 0):.0%} likely under the cap on {n['ads_sales']} ad sales",
                           f"CPA ${cpa:.2f} vs cap ${c['cpa_cap']:.0f}; profit after ads ${n['ads_contribution'] - n['spend']:.2f}. "
                           f"Stage {top['name']} ${top['daily_budget']:.2f} -> ${new:.2f}/day (caps permitting).",
                           top["platform"], top["id"], cell, data=d,
                           propose={"action": "set_budget", "campaign_ids": [top["id"]], "params": {"daily_budget": new}, "kind": "performance"}))
    return out


@register("cpc-affordability", "CPC affordability", action="pause")
def cpc_affordability(ctx: Ctx):
    """Average CPC against the affordable CPC (cap x planning conversion rate)."""
    ca = ctx.s["cpc-affordability"]
    out = []
    for cell, c in ctx.cells.items():
        n = ctx.cell_numbers(cell)
        if n["clicks"] < ca["min_clicks"]:
            continue
        cvr = c.get("planning_cvr") or ctx.s["general"]["planning_cvr"]
        allow = stats.affordable_cpc(c["cpa_cap"], cvr)
        cpc = n["spend"] / n["clicks"]
        if cpc <= ca["ratio"] * allow:
            continue
        need = stats.required_cvr(cpc, c["cpa_cap"])
        ids = [x["id"] for x in ctx.campaigns_of(cell)]
        crit = n["clicks"] >= ca["pause_clicks"] and n["sales"] == 0
        out.append(Finding("cpc-affordability", "critical" if crit else "warning", cell,
                           f"Cell {cell}: ${cpc:.2f} per click needs a {need:.1%} conversion rate to meet the cap",
                           f"Affordable CPC ${allow:.2f} (cap ${c['cpa_cap']:.0f} x {cvr:.0%}). Lower the bid ceiling or narrow the targeting"
                           + ("; no sale after enough clicks: pause." if crit else "."),
                           cell=cell, data={"cpc": round(cpc, 2), "affordable": round(allow, 2), "required_cvr": round(need, 4)},
                           propose={"action": "pause", "campaign_ids": ids, "kind": "performance"} if crit and ids else None))
    return out


@register("refund-spike", "Refund spike", feeds=("orders",), financial=True, action="pause")
def refund_spike(ctx: Ctx):
    """A cell where many recent orders were refunded (device or activation problems)."""
    rs = ctx.s["refund-spike"]
    since = clock.add_days(ctx.today, -rs["days"])
    out = []
    by: dict = {}
    for o in ctx.orders:
        if o["date"] >= since and o["cell"]:
            by.setdefault(o["cell"], []).append(o)
    for cell, os_ in by.items():
        ref = sum(1 for o in os_ if o["refunded"] > 0)
        if len(os_) >= rs["min_orders"] and ref / len(os_) >= rs["rate"]:
            ids = [x["id"] for x in ctx.campaigns_of(cell)]
            out.append(Finding("refund-spike", "critical", cell, f"Cell {cell}: {ref} of {len(os_)} orders refunded in {rs['days']} days",
                               "Check device compatibility, activation and the offer page for this destination.", cell=cell,
                               propose={"action": "pause", "campaign_ids": ids, "kind": "performance"} if ids else None))
    return out


@register("partner-code-collision", "Partner code collision", feeds=("orders",), action="hold")
def partner_code_collision(ctx: Ctx):
    """Orders claimed by a paid click and a partner or creator code. Commission is held."""
    by: dict = {}
    for o in ctx.orders:
        if o["collision"] and o["date"] >= clock.add_days(ctx.today, -30):
            by.setdefault(o["partner_id"], []).append(o)
    held = {r["order_id"]: r["status"] for r in ctx.q("select order_id, status from commission_holds")}
    out = []
    for pid, os_ in by.items():
        open_ = [o for o in os_ if held.get(o["order_id"], "held") == "held"]
        if not open_:
            continue
        out.append(Finding("partner-code-collision", "warning", f"partner:{pid}", f"{len(open_)} order(s) claimed by a paid click and partner {pid}",
                           ", ".join(o["order_id"] for o in open_[:10]) + ". Commission held; credit goes to one channel by precedence. "
                           "Block the code on paid landing pages if this repeats.", data={"orders": [o["order_id"] for o in open_]}))
    return out
