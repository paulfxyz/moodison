"""Money checks added by Moodison: contribution, cash exposure, Bayesian kill/scale, click economics,
refunds and partner collisions. These read our own orders, not platform-reported conversions."""
from __future__ import annotations

import math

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

    Headroom H = cap - spent - lag - reserved is shared in proportion to what each campaign could still spend:
        b_i' = min(b_i, (spent_i + lag_i + H * poss_i / sum(poss)) / od_i)
    A budget is never raised; a campaign whose new budget is under `min_budget` is paused instead.
    Returns {campaign_id: {"action": "set_budget", "daily_budget": x} | {"action": "pause"}}.
    """
    # v0.3: approved increases that the network has not confirmed yet hold headroom too
    H = max(e["cap"] - e["spent"] - e["lag"] - (e.get("reserved") or 0.0), 0.0)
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
            price = ""
            if d.get("kill_regret") is not None:
                price = (f" Priced regret: if the cell is in fact fine, pausing gives up about ${d['kill_regret']:.2f} of profit over "
                         f"{ctx.s['bayes-kill']['regret_horizon_days']} days.")
            tr = d.get("trickle")
            if tr:
                price += f" Keep-alive trickle offered: {tr['why']}."
                prop = {"action": "set_budget", "campaign_ids": ids, "params": {"daily_budget": tr["daily_budget"]}, "kind": "performance"}
            else:
                prop = {"action": "pause", "campaign_ids": ids, "kind": "performance"}
            out.append(Finding("bayes-kill", "critical", cell, title,
                               f"{n['ads_sales']} ad sale(s) on ${n['matured_spend']:.2f} matured spend (lag P90 {ctx.lag_hours:.0f}h).{note}{price}",
                               cell=cell, data=d, propose=prop))
        elif d["decision"] == "hold" and ids and "matur" in d.get("reason", ""):
            out.append(Finding("bayes-kill", "warning", cell, f"Cell {cell}: at the kill line, waiting for recent clicks to mature",
                               f"${n['spend']:.2f} spent, ${n['matured_spend']:.2f} matured. Hold budget; decide after the lag.",
                               cell=cell, data=d))
    return out


@register("bayes-scale", "Bayesian scale gate", feeds=("spend", "orders"), action="alert")
def bayes_scale(ctx: Ctx):
    """Cells with enough decayed ad sales, a high chance that true CPA is under the cap and a profit after ads.

    Evidence only (v0.3): the allocator is the one writer of target budgets, so two writers can no longer
    compound (+20% here and +20% there). Each card carries a loss contract for the next step up.
    """
    from .. import contracts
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
        cur = sum(x["daily_budget"] for x in camps)
        lc = contracts.quote(ctx, cell, d, cur, cur * (1 + ctx.s["allocator"]["step_up"]))
        cpa = n["spend"] / n["ads_sales"] if n["ads_sales"] else 0.0
        out.append(Finding("bayes-scale", "info", cell, f"Cell {cell}: {d.get('p_cpa_below_cap', 0):.0%} likely under the cap on {n['ads_sales']} ad sales",
                           f"CPA ${cpa:.2f} vs cap ${c['cpa_cap']:.0f}; profit after ads ${d.get('profit_lifetime', 0):.2f} lifetime, "
                           f"${d.get('recent_cash', 0):.2f} in the last {ctx.s['fdr']['recent_cash_days']} days. "
                           f"Loss contract for ${cur:.2f} -> ${lc['new_budget']:.2f}/day: risk ${lc['risk_r']:.2f} reserved, "
                           f"1% expected shortfall ${lc['es']:.2f} ({'within' if lc['ok'] else 'outside'} the contract). "
                           f"Rollback if {lc['rollback']}. The allocator stages the budget.",
                           camps[0]["platform"], camps[0]["id"], cell, data={**d, "loss_contract": lc}))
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


def refund_lag_hours(ctx: Ctx) -> float:
    """P90 hours from purchase to refund, from your own refunds (default until there are enough), capped at
    `lag_hours_max` (7 days)."""
    rs = ctx.s["refund-spike"]
    if "refund_lag" not in ctx._cache:
        lags = []
        for r in ctx.q("select b.ts bts, r.ts rts from order_events r join order_events b on b.order_id=r.order_id"
                       " and b.event_type='purchase' where r.event_type in ('refund','partial_refund')"):
            try:
                lags.append((clock.parse(r["rts"]) - clock.parse(r["bts"])).total_seconds() / 3600)
            except (TypeError, ValueError):
                continue
        lag = (stats.p90(lags) if len(lags) >= rs["lag_min_refunds"] else None) or rs["lag_hours_default"]
        # capped: a burst of late refunds (fraud) must not stretch the lag until the burst itself is hidden
        ctx._cache["refund_lag"] = min(lag, rs.get("lag_hours_max", 168))
    return ctx._cache["refund_lag"]


@register("refund-spike", "Refund spike", feeds=("orders",), financial=True, action="pause")
def refund_spike(ctx: Ctx):
    """A cell whose refund rate is very likely above twice its package's rate (device or activation problems).

    v0.3: Beta-Binomial against the package rate, on orders older than the refund lag P90 (a young order has
    not had time to be refunded), so one refund in five orders no longer pauses a cell. The package rate excludes
    the cell and is shrunk toward the shop-wide rate with `prior_orders` pseudo-orders:
        rate_cell ~ Beta(m p_pkg + r, m (1 - p_pkg) + n - r),  critical when P(rate_cell > multiple x p_pkg) >= p.
    """
    import datetime as dt
    rs = ctx.s["refund-spike"]
    lag = refund_lag_hours(ctx)
    ripe = clock.iso(clock.now() - dt.timedelta(hours=lag))
    since = clock.add_days(ctx.today, -(rs["days"] + int(math.ceil(lag / 24))))
    pk: dict = {}
    by: dict = {}
    for o in ctx.orders:
        if not o["cell"] or (o["ts"] or "") > ripe:
            continue
        pack = (ctx.cells.get(o["cell"]) or {}).get("pack") or ""
        x = pk.setdefault(pack, [0, 0])
        x[0] += 1
        x[1] += o["refunded"] > 0
        if o["date"] >= since:
            by.setdefault(o["cell"], []).append(o)
    out = []
    for cell, os_ in by.items():
        n = len(os_)
        if n < rs["min_orders"]:
            continue
        r = sum(1 for o in os_ if o["refunded"] > 0)
        pack = (ctx.cells.get(cell) or {}).get("pack") or ""
        pn, pr = pk.get(pack, [0, 0])
        # the package without this cell, shrunk toward the shop-wide rate without this cell (a package that only this
        # cell sells has no baseline of its own; a Laplace 1/2 there made the check unable to fire)
        an, ar = sum(v[0] for v in pk.values()) - n, sum(v[1] for v in pk.values()) - r
        p_all = (ar + 0.5) / (an + 1) if an > 0 else rs["floor_rate"]
        k = rs["prior_orders"]
        p_pkg = max((pr - r + k * p_all) / (pn - n + k), rs["floor_rate"])
        m = rs["prior_orders"]
        a, b = m * p_pkg + r, m * (1 - p_pkg) + n - r
        thr = min(rs["multiple"] * p_pkg, 0.99)
        p_high = 1 - stats.beta_cdf(thr, a, b)
        if p_high >= rs["p"]:
            ids = [x["id"] for x in ctx.campaigns_of(cell)]
            out.append(Finding("refund-spike", "critical", cell, f"Cell {cell}: {r} of {n} matured orders refunded",
                               f"P(refund rate > {thr:.0%}, {rs['multiple']:g}x the package rate) = {p_high:.0%}. "
                               "Check device compatibility, activation and the offer page for this destination.", cell=cell,
                               data={"refunds": r, "orders": n, "package_rate": round(p_pkg, 4), "p_high": round(p_high, 4),
                                     "lag_hours": round(lag, 1)},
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
        # v0.3: an order with no hold row is "absent", not held (a hold is never invented)
        open_ = [o for o in os_ if held.get(o["order_id"], "absent") == "held"]
        if not open_:
            continue
        out.append(Finding("partner-code-collision", "warning", f"partner:{pid}", f"{len(open_)} order(s) claimed by a paid click and partner {pid}",
                           ", ".join(o["order_id"] for o in open_[:10]) + ". Commission held; credit goes to one channel by precedence. "
                           "Block the code on paid landing pages if this repeats.", data={"orders": [o["order_id"] for o in open_]}))
    return out


@register("loss-contract", "Loss contract", feeds=("spend", "orders"), financial=True, action="budget")
def loss_contract(ctx: Ctx):
    """Scale steps whose loss went past the reserved risk: stage the rollback to the old budget."""
    from .. import contracts
    contracts.settle(ctx)
    out = []
    camps = {c["id"]: c for c in ctx.campaigns}
    for k in ctx.q("select * from loss_contracts where status='breached'"):
        c = camps.get(k["campaign_id"])
        if not c or not safety_active(c["status"]) or (c["daily_budget"] or 0) <= k["old_budget"] + 1e-9:
            ctx.con.execute("update loss_contracts set status='rolled_back' where id=?", (k["id"],))
            continue
        out.append(Finding("loss-contract", "critical", f"contract:{k['id']}",
                           f"Cell {k['cell']}: the scale step lost ${-k['realised']:.2f}, past the ${k['risk_r']:.2f} contract",
                           f"Predicted median ${k['predicted_p50']:.2f}, 1% shortfall ${k['predicted_es']:.2f}. "
                           f"Roll {c['name']} back to ${k['old_budget']:.2f}/day.", c["platform"], c["id"], k["cell"],
                           data={"contract": k["id"], "realised": k["realised"]},
                           propose={"action": "set_budget", "campaign_ids": [c["id"]], "params": {"daily_budget": k["old_budget"]},
                                    "kind": "performance"}))
    return out
