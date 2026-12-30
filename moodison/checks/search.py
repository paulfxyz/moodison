"""Search-term and keyword checks (Madison's catalogue), judged in CPA caps instead of fixed money floors.

A $3 search term with no sale says almost nothing; a term that spent a whole CPA cap with no sale is
worth a human look. Clearly wrong intent (off-brand words) is flagged from the first click.
"""
from __future__ import annotations

import re

from .. import clock
from .base import Ctx, Finding, register


def _cap_for(ctx: Ctx, cell: str | None, campaign_id: str) -> float:
    if not cell:
        c = next((x for x in ctx.campaigns if x["id"] == campaign_id), None)
        cell = c["cell"] if c else None
    cap = (ctx.cells.get(cell) or {}).get("cpa_cap")
    return cap or 10.0


def _names(ctx: Ctx) -> dict:
    return {c["id"]: c["name"] for c in ctx.campaigns}


@register("search-term-waste", "Wasted search terms", feeds=("search_terms",), action="negative")
def search_term_waste(ctx: Ctx):
    """Search terms that spent at least one CPA cap with no conversion."""
    sw = ctx.s["search-term-waste"]
    since = clock.add_days(ctx.today, -sw["days"])
    by: dict = {}
    for t in ctx.q("select platform, campaign_id, term, max(cell) cell, sum(clicks) c, sum(spend) s, sum(conversions) v"
                   " from search_terms where date>=? group by platform, campaign_id, term", (since,)):
        if (t["v"] or 0) == 0 and t["s"] >= sw["spend_caps"] * _cap_for(ctx, t["cell"], t["campaign_id"]):
            by.setdefault((t["platform"], t["campaign_id"]), []).append(t)
    names, out = _names(ctx), []
    for (plat, cid), ts in by.items():
        ts = sorted(ts, key=lambda t: -t["s"])[: sw["top"]]
        out.append(Finding("search-term-waste", "warning", names.get(cid, cid),
                           f"{names.get(cid, cid)}: {len(ts)} search term(s) spent a CPA cap with no sale",
                           "; ".join(f'"{t["term"]}" ${t["s"]:.2f}' for t in ts) + ". Review, then add as negatives.",
                           plat, cid, data={"terms": [t["term"] for t in ts]}))
    return out


@register("keyword-waste", "Wasted keywords", feeds=("search_terms",), action="pause")
def keyword_waste(ctx: Ctx):
    """Keywords that spent 1.5 CPA caps (critical from 4) with no conversion."""
    kw = ctx.s["keyword-waste"]
    by: dict = {}
    for k in ctx.q("select * from keywords where status='enabled' and conversions=0"):
        cap = _cap_for(ctx, None, k["campaign_id"])
        if k["spend"] >= kw["spend_caps"] * cap:
            k["sev"] = "critical" if k["spend"] >= kw["critical_caps"] * cap else "warning"
            by.setdefault((k["platform"], k["campaign_id"]), []).append(k)
    names, out = _names(ctx), []
    for (plat, cid), ks in by.items():
        ks = sorted(ks, key=lambda k: -k["spend"])[: kw["top"]]
        sev = "critical" if any(k["sev"] == "critical" for k in ks) else "warning"
        out.append(Finding("keyword-waste", sev, names.get(cid, cid), f"{names.get(cid, cid)}: {len(ks)} keyword(s) spent with no sale",
                           "; ".join(f'[{k["match_type"]}] {k["keyword"]} ${k["spend"]:.2f}' for k in ks) + ". Pause them or cut their bids.",
                           plat, cid))
    return out


def _tokens(s: str) -> list[str]:
    return re.findall(r"[\w']+", s.lower())


def blocks(neg: str, neg_match: str, kw: str) -> bool:
    """Does a negative keyword block a positive keyword? Google/Microsoft negative match semantics:
    exact = same words in the same order; phrase = the words appear in that order, contiguous;
    broad = all words appear in any order. Negatives do not match close variants."""
    n, k = _tokens(neg), _tokens(kw)
    if not n:
        return False
    m = (neg_match or "broad").lower()
    if m == "exact":
        return n == k
    if m == "phrase":
        return any(k[i:i + len(n)] == n for i in range(len(k) - len(n) + 1))
    return set(n) <= set(k)


@register("negative-conflict", "Blocked keywords", feeds=("search_terms",), action="alert")
def negative_conflict(ctx: Ctx):
    """A negative keyword that blocks a keyword you bid on."""
    top = ctx.s["negative-conflict"]["top"]
    negs = ctx.q("select * from negatives")
    by: dict = {}
    for k in ctx.q("select * from keywords where status='enabled'"):
        for n in negs:
            same_scope = n["campaign_id"] in (k["campaign_id"], "*") and (not n["ad_group"] or n["ad_group"] == k["ad_group"])
            if n["platform"] == k["platform"] and same_scope and blocks(n["keyword"], n["match_type"], k["keyword"]):
                by.setdefault((k["platform"], k["campaign_id"]), []).append((k, n))
    names, out = _names(ctx), []
    for (plat, cid), pairs in by.items():
        pairs = pairs[:top]
        out.append(Finding("negative-conflict", "warning", names.get(cid, cid), f"{names.get(cid, cid)}: {len(pairs)} keyword(s) blocked by a negative",
                           "; ".join(f'"{k["keyword"]}" blocked by -{n["keyword"]} ({n["match_type"]}, {n["scope"]})' for k, n in pairs)
                           + ". Remove or narrow the negative.", plat, cid))
    return out


@register("off-brand", "Off-target searches", feeds=("search_terms",), action="negative")
def off_brand(ctx: Ctx):
    """Searches containing a word of someone who is not a buyer."""
    ob = ctx.s["off-brand"]
    if not ob["words"]:
        return []
    rx = re.compile(r"\b(" + "|".join(re.escape(w) for w in ob["words"]) + r")\b", re.I)
    by: dict = {}
    for t in ctx.q("select platform, campaign_id, term, sum(clicks) c, sum(spend) s, sum(conversions) v from search_terms"
                   " where date>=? group by platform, campaign_id, term", (clock.add_days(ctx.today, -28),)):
        if rx.search(t["term"]) and t["c"] >= ob["min_clicks"] and not t["v"]:
            by.setdefault((t["platform"], t["campaign_id"]), []).append(t)
    names, out = _names(ctx), []
    for (plat, cid), ts in by.items():
        ts = sorted(ts, key=lambda t: -t["s"])[: ob["top"]]
        out.append(Finding("off-brand", "warning", names.get(cid, cid), f"{names.get(cid, cid)}: {len(ts)} search(es) from people who are not buyers",
                           "; ".join(f'"{t["term"]}" ({t["c"]} clicks, ${t["s"]:.2f})' for t in ts) + ". Add the words as negatives.",
                           plat, cid, data={"terms": [t["term"] for t in ts]}))
    return out


@register("term-cpc-outlier", "Overpriced search terms", feeds=("search_terms",))
def term_cpc_outlier(ctx: Ctx):
    """A search term whose click price is far above its campaign's."""
    oc = ctx.s["term-cpc-outlier"]
    since = clock.add_days(ctx.today, -oc["days"])
    names, out = _names(ctx), []
    for g in ctx.q("select platform, campaign_id, sum(clicks) c, sum(spend) s from search_terms where date>=? group by platform, campaign_id", (since,)):
        if not g["c"]:
            continue
        avg = g["s"] / g["c"]
        terms = ctx.q("select term, sum(clicks) c, sum(spend) s from search_terms where date>=? and campaign_id=? and platform=? group by term",
                      (since, g["campaign_id"], g["platform"]))
        bad = sorted([t for t in terms if t["c"] and t["s"] >= oc["min_spend"] and t["s"] / t["c"] >= max(oc["min_cpc"], oc["ratio"] * avg)],
                     key=lambda t: -t["s"])[: oc["top"]]
        if bad:
            cid = g["campaign_id"]
            out.append(Finding("term-cpc-outlier", "warning", names.get(cid, cid), f"{names.get(cid, cid)}: {len(bad)} search term(s) cost far more per click",
                               "; ".join(f'"{t["term"]}" ${t["s"] / t["c"]:.2f}/click' for t in bad) + f" vs ${avg:.2f} average.", g["platform"], cid))
    return out


@register("geo-leak", "Geo and network leak", action="exclusion")
def geo_leak(ctx: Ctx):
    """Spend outside the cell's intended countries or networks."""
    gl = ctx.s["geo-leak"]
    since = clock.add_days(ctx.today, -gl["days"])
    out = []
    names = {c["id"]: c for c in ctx.campaigns}
    for cid in {r["campaign_id"] for r in ctx.q("select distinct campaign_id from geo_spend where date>=?", (since,))}:
        c = names.get(cid)
        cell = ctx.cells.get(c["cell"]) if c else None
        if not cell or not cell.get("intended_geo"):
            continue
        allowed = {x.strip().upper() for x in cell["intended_geo"].split(",") if x.strip()}
        rs = ctx.q("select country, network, sum(spend) s from geo_spend where campaign_id=? and date>=? group by country, network", (cid, since))
        total = sum(r["s"] for r in rs)
        leak = sum(r["s"] for r in rs if (r["country"] or "").upper() not in allowed or (r["network"] or "") in ("display", "audience_network", "partners"))
        if total and leak >= gl["min_spend"] and leak / total > gl["share"]:
            where = ", ".join(sorted({f"{r['country']}/{r['network'] or 'search'}" for r in rs
                                      if (r["country"] or "").upper() not in allowed or (r["network"] or "") in ("display", "audience_network", "partners")}))
            out.append(Finding("geo-leak", "warning", c["name"], f"{c['name']}: {leak / total:.0%} of spend went outside the target (${leak:.2f})",
                               f"Intended: {cell['intended_geo']}. Leaks: {where}. Stage an exclusion or use 'presence' location targeting.",
                               c["platform"], cid, c["cell"], data={"leak": round(leak, 2), "total": round(total, 2)}))
    return out


@register("negative-mining", "Mined negative keywords", feeds=("search_terms",), action="negative")
def negative_mining(ctx: Ctx):
    """Words far more common in wasted searches than in converting ones (log-odds, BH-FDR), as a shared negative list."""
    from .. import negatives
    found = negatives.mine(ctx.con, ctx.s, ctx.today)
    ok = [c for c in found if not c["blocked_by_guard"]]
    ctx._cache["negative_mining"] = found
    out = []
    by: dict = {}
    for c in ok:
        by.setdefault(c["platform"], []).append(c)
    for plat, cs in by.items():
        cs = cs[: ctx.s["negative-mining"]["top"]]
        spend = sum(c["waste_spend"] for c in cs)
        out.append(Finding("negative-mining", "info", f"{plat} shared negatives",
                           f"{plat}: {len(cs)} phrase negative(s) proposed for a shared list (${spend:.2f} wasted)",
                           "; ".join(f'"{c["ngram"]}" ({c["waste_clicks"]} wasted clicks, q={c["q"]})' for c in cs)
                           + ". Each is selected under FDR q=%.2f and never appears in a converting search." % ctx.s["negative-mining"]["q"],
                           plat, f"shared-negatives:{plat}", data={"ngrams": cs}))
    return out
