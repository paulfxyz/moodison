"""Delivery checks ported from Madison's catalogue, scaled to $5-50/day budgets."""
from __future__ import annotations

from .. import clock
from ..config import SEARCH_PLATFORMS
from .base import Ctx, Finding, register

ACTIVE = ("active", "enabled", "")


@register("spend-pace", "Spend pace", financial=True, action="pause")
def spend_pace(ctx: Ctx):
    """A campaign spending much faster or slower than its daily budget allows at this hour."""
    c_ = ctx.s["spend-pace"]
    frac = clock.day_fraction(ctx.tz)
    out = []
    for c in ctx.campaigns:
        b = c["daily_budget"] if c["budget_type"] in (None, "daily") else None
        if not b or c["status"] not in ACTIVE:
            continue
        sp, expected = c["spent_today"], b * frac
        base = dict(platform=c["platform"], campaign_id=c["id"], cell=c["cell"], data={"spend": sp, "budget": b, "expected": round(expected, 2)})
        if sp >= c_["budget_multiple"] * b:
            out.append(Finding("spend-pace", "critical", c["name"], f"{c['name']} spent ${sp:.2f}, {sp / b:.1f}x its daily budget",
                               f"Daily budget ${b:.2f}. Above {c_['budget_multiple']:g}x the budget, stop it.", **base,
                               propose={"action": "pause", "campaign_ids": [c["id"]], "kind": "safety"}))
        elif expected >= c_["min_expected"] and sp >= c_["open_high"] * expected:
            sev = "critical" if sp >= c_["critical_high"] * expected else "warning"
            out.append(Finding("spend-pace", sev, c["name"], f"{c['name']} is spending {sp / expected:.1f}x faster than its budget pace",
                               f"${sp:.2f} so far today against ${expected:.2f} expected at this hour (budget ${b:.2f}).", **base))
        elif expected >= c_["min_expected"] and frac >= 0.5 and sp <= c_["open_low"] * expected:
            out.append(Finding("spend-pace", "warning", c["name"], f"{c['name']} is spending slowly: ${sp:.2f} of ${expected:.2f} expected",
                               "Underdelivery: bids too low, audience too narrow, or ads in review.", **base))
    return out


@register("zero-delivery", "Ads showing")
def zero_delivery(ctx: Ctx):
    """An active campaign that usually shows ads and has shown none for some hours."""
    z = ctx.s["zero-delivery"]
    import datetime as dt
    cutoff = clock.iso(ctx.now - dt.timedelta(hours=z["window_hours"]))
    out = []
    for c in ctx.campaigns:
        if c["status"] not in ACTIVE:
            continue
        y = ctx.one("select impressions i from daily_metrics where campaign_id=? and date=?", (c["id"], ctx.yesterday))
        snaps = ctx.snaps_today().get(c["id"], [])
        old = [x for x in snaps if x["ts"] <= cutoff]
        if y and (y["i"] or 0) >= z["min_day_impressions"] and old and snaps[-1]["ts"] > cutoff \
                and snaps[-1]["impressions"] == old[-1]["impressions"]:
            out.append(Finding("zero-delivery", "critical", c["name"], f"{c['name']} has shown no ads for {z['window_hours']} hours",
                               f"Yesterday it had {y['i']} impressions. Check disapprovals, billing and budget.",
                               c["platform"], c["id"], c["cell"]))
    return out


@register("status-flip", "Campaign status")
def status_flip(ctx: Ctx):
    """A campaign whose status changed between the last two readings."""
    out = []
    names = {c["id"]: c for c in ctx.campaigns}
    for cid, snaps in ctx.snaps_today().items():
        if len(snaps) > 1 and snaps[-1]["status"] != snaps[-2]["status"]:
            c = names.get(cid, {"name": cid, "platform": "", "cell": None})
            out.append(Finding("status-flip", "info", c["name"], f"{c['name']} went from {snaps[-2]['status'] or '?'} to {snaps[-1]['status'] or '?'}",
                               "Someone or something changed this campaign's status since the last sweep.", c["platform"], cid, c["cell"]))
    return out


def _baseline_cpc(ctx: Ctx, cid: str, days: int, min_clicks: int, until: str):
    r = ctx.one("select sum(spend) s, sum(clicks) c from daily_metrics where campaign_id=? and date>=? and date<?",
                (cid, clock.add_days(until, -days), until))
    if r and (r["c"] or 0) >= min_clicks:
        return r["s"] / r["c"]
    return None


@register("cpc-blowout", "Click price spike", financial=True, action="pause")
def cpc_blowout(ctx: Ctx):
    """One hour whose cost per click is far above the campaign's usual."""
    cb = ctx.s["cpc-blowout"]
    out = []
    names = {c["id"]: c for c in ctx.campaigns}
    for cid, snaps in ctx.snaps_today().items():
        if len(snaps) < 2:
            continue
        a, b = snaps[-2], snaps[-1]
        dsp, dcl = b["spend"] - a["spend"], b["clicks"] - a["clicks"]
        base = _baseline_cpc(ctx, cid, cb["baseline_days"], cb["min_baseline_clicks"], ctx.today)
        c = names.get(cid, {"name": cid, "platform": "", "cell": None})
        if base and dsp >= cb["min_hour_spend"] and dcl > 0 and dsp / dcl >= cb["ratio"] * base:
            out.append(Finding("cpc-blowout", "critical", c["name"], f"{c['name']}: clicks cost ${dsp / dcl:.2f} in the last hour, {dsp / dcl / base:.1f}x usual",
                               f"${dsp:.2f} for {dcl} clicks; usual ${base:.2f} per click.", c["platform"], cid, c["cell"],
                               propose={"action": "pause", "campaign_ids": [cid], "kind": "safety"}))
    return out


@register("cpc-drift", "Cost per click")
def cpc_drift(ctx: Ctx):
    """Yesterday's cost per click against the campaign's last weeks."""
    cd = ctx.s["cpc-drift"]
    out = []
    for r in ctx.q("select d.*, c.name from daily_metrics d left join campaigns c on c.id=d.campaign_id where d.date=?", (ctx.yesterday,)):
        if (r["spend"] or 0) < cd["min_spend"] or not r["clicks"]:
            continue
        base = _baseline_cpc(ctx, r["campaign_id"], cd["baseline_days"], cd["min_baseline_clicks"], ctx.yesterday)
        if not base:
            continue
        cpc = r["spend"] / r["clicks"]
        if cpc >= cd["open"] * base:
            out.append(Finding("cpc-drift", "critical" if cpc >= cd["critical"] * base else "warning", r["name"] or r["campaign_id"],
                               f"{r['name']}: ${cpc:.2f} per click yesterday, {cpc / base:.1f}x usual",
                               f"Usual ${base:.2f} over {cd['baseline_days']} days. Competition, a bid change, or broad matches.",
                               r["platform"], r["campaign_id"], r["cell"]))
    return out


@register("frequency", "Ad frequency")
def frequency(ctx: Ctx):
    """The same people seeing an ad too often over 7 days (social networks)."""
    fq = ctx.s["frequency"]
    out = []
    names = {c["id"]: c for c in ctx.campaigns}
    for cid, snaps in ctx.snaps_today().items():
        last = snaps[-1]
        c = names.get(cid)
        if not c or c["platform"] not in fq["platforms"] or not last["reach7"]:
            continue
        f = last["impressions7"] / last["reach7"]
        mx = fq["max_meta"] if c["platform"] == "meta" else fq["max_other"]
        if f > mx:
            out.append(Finding("frequency", "warning", c["name"], f"{c['name']}: the same people saw these ads {f:.1f} times this week",
                               f"Above {mx}. Refresh the creative or widen the audience.", c["platform"], cid, c["cell"]))
    return out


@register("budget-limited", "Budget limits")
def budget_limited(ctx: Ctx):
    """Search impression share lost to budget or rank, reported only for cells that make money.

    Madison flags any lost share; at small budgets, lost share on a losing cell is not money on the table.
    """
    bl = ctx.s["budget-limited"]
    since = clock.add_days(ctx.today, -bl["days"])
    out = []
    for r in ctx.q("select d.campaign_id, d.platform, d.cell, c.name, avg(lost_is_budget) lb, avg(lost_is_rank) lr from daily_metrics d"
                   " left join campaigns c on c.id=d.campaign_id where d.date>=? and lost_is_budget is not null group by d.campaign_id", (since,)):
        if r["platform"] not in SEARCH_PLATFORMS or not r["cell"]:
            continue
        n = ctx.cell_numbers(r["cell"])
        profitable = n["contribution"] - n["spend"] > 0
        if (r["lb"] or 0) >= bl["open"] and profitable:
            out.append(Finding("budget-limited", "info", r["name"], f"{r['name']} loses {r['lb']:.0%} of searches to its budget",
                               "The cell makes money after ads; see bayes-scale before raising the budget.", r["platform"], r["campaign_id"], r["cell"]))
        if (r["lr"] or 0) >= bl["rank_open"]:
            out.append(Finding("budget-limited", "info", r["name"] + " (rank)", f"{r['name']} loses {r['lr']:.0%} of searches to ad rank",
                               "A bid or quality problem. Do not raise bids above the affordable CPC.", r["platform"], r["campaign_id"] + ":rank", r["cell"]))
    return out


@register("moment-ended", "Moment ended", feeds=(), action="pause")
def moment_ended(ctx: Ctx):
    """Cells built for a moment (a holiday, ski week) that has ended: pause their campaigns."""
    from .. import moments
    out = []
    ms = {m["id"]: m for m in moments.all_(ctx.con) if moments.status(m, ctx.today) == "ended"}
    if not ms:
        return out
    for cell, c in ctx.cells.items():
        m = ms.get(c.get("moment") or "")
        if not m or m["country"] not in ("*", "", c.get("country") or "") or (c.get("state") or "live") == "retired":
            continue
        ids = [x["id"] for x in ctx.campaigns_of(cell)]
        if not ids:
            continue
        out.append(Finding("moment-ended", "warning", cell, f"Cell {cell}: its moment \"{m['label'] or m['id']}\" ended on {m['end']}",
                           f"{len(ids)} campaign(s) still running for a moment that is over. Pause them; the cell is marked retiring.",
                           cell=cell, data={"moment": m["id"], "end": m["end"]},
                           propose={"action": "pause", "campaign_ids": ids, "kind": "performance"}))
    return out
