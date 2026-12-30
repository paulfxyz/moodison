"""Tracking and data checks: freshness, funnel, click loss, reconciliation, tracking break."""
from __future__ import annotations

import datetime as dt

from .. import clock, freshness
from ..config import SEARCH_PLATFORMS
from .base import Ctx, Finding, register


@register("data-freshness", "Data freshness", feeds=(), financial=True)
def data_freshness(ctx: Ctx):
    """A feed that has not synced within its limit. Its checks are UNKNOWN until it does."""
    out = []
    st = freshness.status(ctx.con, ctx.s)
    for name in freshness.PERFORMANCE_FEEDS:
        if name not in st:
            out.append(Finding("data-freshness", "critical", f"feed:{name}", f"The {name} feed has never synced",
                               "Every check that reads it is UNKNOWN, and no performance-based change can run."))
    for name, f in st.items():
        if f["fresh"]:
            continue
        age = "never" if f["age_hours"] is None else f"{f['age_hours']:.1f}h ago"
        out.append(Finding("data-freshness", "critical", f"feed:{name}", f"The {name} feed is stale (last good sync {age})",
                           f"Limit {f['limit_hours']:g}h for a {f['kind']} feed. Checks that read it are UNKNOWN, and no "
                           f"performance-based change can run." + (f" Last error: {f['last_error']}" if f["last_error"] else ""),
                           data=f))
    return out


def _since(ctx: Ctx, hours: float) -> str:
    return clock.iso(ctx.now - dt.timedelta(hours=hours))


@register("funnel-step-drop", "Funnel step drop", feeds=("lp",), action="pause")
def funnel_step_drop(ctx: Ctx):
    """Landing-page views that do not reach the CTA, or CTA clicks that do not reach checkout."""
    fs = ctx.s["funnel-step-drop"]
    out = []
    for r in ctx.q("select cell, sum(type='view') v, sum(type='cta') c, sum(type='checkout') k from lp_events where ts>=? and cell is not null"
                   " group by cell", (_since(ctx, fs["hours"]),)):
        v, c, k = r["v"] or 0, r["c"] or 0, r["k"] or 0
        if v >= fs["min_views"] and c / v < fs["cta_rate"]:
            out.append(Finding("funnel-step-drop", "warning", f"{r['cell']}:cta", f"Cell {r['cell']}: {c} of {v} visitors clicked the offer ({c / v:.0%})",
                               f"Below {fs['cta_rate']:.0%}. Check the pack selector, the price and the page on mobile.", cell=r["cell"]))
        if c >= fs["min_cta"] and k / c < fs["checkout_rate"]:
            out.append(Finding("funnel-step-drop", "critical", f"{r['cell']}:checkout", f"Cell {r['cell']}: {k} of {c} offer clicks reached checkout",
                               f"Below {fs['checkout_rate']:.0%}: the checkout link or the coupon may be broken. Test a purchase by hand.",
                               cell=r["cell"]))
    return out


@register("click-to-lp-loss", "Click to landing-page loss", feeds=("spend", "lp"), action="exclusion")
def click_to_lp_loss(ctx: Ctx):
    """Platform clicks that never reach the landing page (junk traffic, redirects, prefetch)."""
    cl = ctx.s["click-to-lp-loss"]
    since = _since(ctx, cl["hours"])
    d0 = clock.local_date(since, ctx.tz)
    out = []
    for r in ctx.q("select cell, platform, sum(clicks) c from daily_metrics where date>=? and cell is not null group by cell, platform", (d0,)):
        if (r["c"] or 0) < cl["min_clicks"]:
            continue
        reqs = ctx.one("select count(*) n from lp_events where ts>=? and cell=? and lower(utm_source)=? and type in ('request','view')",
                       (since, r["cell"], r["platform"]))["n"]
        ratio = reqs / r["c"]
        limit = cl["search_loss"] if r["platform"] in SEARCH_PLATFORMS else cl["social_loss"]
        loss = 1 - ratio
        if loss > limit:
            sev = "critical" if ratio < cl["critical_ratio"] else "warning"
            out.append(Finding("click-to-lp-loss", sev, f"{r['cell']}:{r['platform']}",
                               f"Cell {r['cell']} on {r['platform']}: {loss:.0%} of {r['c']} clicks never reached the page",
                               f"{reqs} page requests for {r['c']} clicks; limit {limit:.0%} loss. Exclude junk placements "
                               "(audience network, display expansion) or fix the redirect. Consent refusals cause some loss.",
                               r["platform"], cell=r["cell"], data={"clicks": r["c"], "requests": reqs}))
    return out


@register("purchase-reconciliation", "Purchase reconciliation", feeds=("orders",), financial=True, action="hold")
def purchase_reconciliation(ctx: Ctx):
    """Checkout orders missing from the webhook, and paid orders the ad networks never acknowledged."""
    pr = ctx.s["purchase-reconciliation"]
    out = []
    t_order = _since(ctx, pr["order_minutes"] / 60)
    missing = ctx.q("select c.order_id from checkout_orders c left join order_events e on e.order_id=c.order_id and e.event_type='purchase'"
                    " where e.order_id is null and c.ts<=?", (t_order,))
    if missing:
        out.append(Finding("purchase-reconciliation", "critical", "webhook", f"{len(missing)} paid order(s) never reached the webhook",
                           ", ".join(m["order_id"] for m in missing[:10]) + ". Sales are undercounted: kill decisions are unsafe until fixed.",
                           data={"orders": [m["order_id"] for m in missing]}))
    t_up = _since(ctx, pr["upload_hours"])
    eligible = ctx.q("select order_id, lower(utm_source) src, ts from order_events where event_type='purchase' and click_id is not null"
                     " and lower(coalesce(utm_source,'')) in ('google','microsoft','bing','meta','facebook','reddit')")
    acks = {(r["order_id"], r["platform"]) for r in ctx.q("select order_id, platform from uploads where acked_at is not null")}
    norm = {"bing": "microsoft", "facebook": "meta"}
    late = [e for e in eligible if e["ts"] <= t_up and (e["order_id"], norm.get(e["src"], e["src"])) not in acks]
    if late:
        out.append(Finding("purchase-reconciliation", "critical", "uploads", f"{len(late)} paid order(s) not acknowledged by the ad network after {pr['upload_hours']}h",
                           ", ".join(f"{e['order_id']} ({e['src']})" for e in late[:10]) + ". Retry the offline upload; freeze scaling until fixed.",
                           data={"orders": [e["order_id"] for e in late]}))
    matured = [e for e in eligible if e["ts"] <= t_up]
    if len(matured) >= pr["min_orders"]:
        rate = 1 - len(late) / len(matured)
        if rate < pr["match_rate"]:
            out.append(Finding("purchase-reconciliation", "warning", "match-rate", f"Only {rate:.0%} of paid orders were matched by the networks",
                               f"{len(matured) - len(late)} of {len(matured)}. Below {pr['match_rate']:.0%}: platform bidding learns from wrong data."))
    # platforms claiming more sales than happened
    since7 = clock.add_days(ctx.today, -7)
    recent: dict = {}
    for o in ctx.orders:                     # one pass, not one pass per cell
        if o["date"] >= since7:
            recent[o["cell"]] = recent.get(o["cell"], 0) + 1
    for r in ctx.q("select cell, sum(platform_conversions) pc from daily_metrics where date>=? and cell is not null group by cell",
                   (since7,)):
        ours = recent.get(r["cell"], 0)
        if (r["pc"] or 0) >= 3 and r["pc"] > 1.5 * max(ours, 1):
            out.append(Finding("purchase-reconciliation", "info", f"claims:{r['cell']}", f"Cell {r['cell']}: networks claim {r['pc']:.0f} conversions, we recorded {ours} sales",
                               "Platforms count view-through and modelled conversions. Moodison decides on recorded sales only.", cell=r["cell"]))
    return out


@register("tracking-break", "Landing-page tracking", feeds=("spend", "lp"), financial=True)
def tracking_break(ctx: Ctx):
    """Ad clicks today but no tracked landing-page visit at all."""
    tb = ctx.s["tracking-break"]
    clicks = sum(c["clicks_today"] for c in ctx.campaigns)
    if clicks < tb["min_clicks"]:
        return []
    views = ctx.one("select count(*) n from lp_events where ts>=? and type in ('view','request') and utm_source is not null",
                    (_since(ctx, tb["hours"]),))["n"]
    if views:
        return []
    return [Finding("tracking-break", "critical", "landing pages", f"{clicks} ad clicks today but no tracked landing-page visit",
                    "The page tracker or the UTM tags are broken. Sales cannot be matched to ads until fixed.")]
