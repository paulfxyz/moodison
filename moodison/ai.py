"""Model helpers for penny campaigns at scale: angle ideas, localisation, search-term triage.

Rules first, models second, money never: nothing here sets a budget, pauses a campaign or decides a
cell. Every helper has a deterministic fallback, so Moodison works the same with no model key.

- Cache: one answer per sha256(skill version, tier, brain hash, offer, locale, network, input), kept
  `ai.cache_days`. A 5,000-cell batch in 12 languages asks each distinct question once.
- Cost targets: a call is skipped (fallback used) when its worst-case cost is above the target:
  min(daily model budget x purpose share, cells x ai.launch_cost_per_cell, ad spend x ai.max_share_of_spend).
- Strict JSON: answers are parsed and validated (allowed keys, length limits, claim ids that exist,
  numbers that appear in the source). Anything else is dropped, not repaired.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re

from . import clock, llm
from .config import load as load_settings
from .db import one

SKILL_VERSION = "ai-1"
ANGLE_MAX, HEADLINE_MAX = 24, 60
FALLBACK_ANGLES = ["value", "no-roaming-bill", "set-up-at-home", "one-esim-many-phones", "instant-delivery", "keep-whatsapp"]


def _brain_hash() -> str:
    try:
        from .brain import load_brain
        return hashlib.sha256(load_brain().encode()).hexdigest()[:12]
    except Exception:  # noqa: BLE001
        return "none"


def cache_key(purpose: str, tier: str, offer: str, locale: str, network: str, payload) -> str:
    raw = json.dumps([SKILL_VERSION, purpose, tier, _brain_hash(), offer, locale, network, payload], sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


def _cached(con, k: str):
    r = one(con, "select response, expires_at from llm_cache where key=?", (k,))
    if r and (not r["expires_at"] or clock.parse(r["expires_at"]) > clock.now()):
        con.execute("update llm_cache set hits=hits+1 where key=?", (k,))
        return json.loads(r["response"])
    return None


def _store(con, k: str, purpose: str, value, days: int) -> None:
    con.execute("insert or replace into llm_cache(key, purpose, model, response, cost, created_at, expires_at, hits)"
                " values(?,?,?,?,?,?,?,0)", (k, purpose, "", json.dumps(value), 0.0, clock.iso(),
                                             clock.iso(clock.now() + dt.timedelta(days=days))))


def cost_target(con, purpose: str, cells: int = 1, s: dict | None = None) -> float:
    """The most one call for `purpose` may cost, in USD."""
    s = s or load_settings(con)
    A = s["ai"]
    share = A["purpose_budgets"].get(purpose, A["purpose_budgets"]["other"])
    spend = one(con, "select coalesce(sum(spend),0) s from daily_metrics where date>=?",
                (clock.add_days(clock.today("UTC"), -7),))["s"] / 7.0
    targets = [s["llm"]["daily_budget_usd"] * share, max(cells, 1) * A["launch_cost_per_cell"]]
    if spend > 0:
        targets.append(spend * A["max_share_of_spend"])
    return min(targets)


def _ask(con, purpose: str, system: str, user: str, tier: str, max_tokens: int, cells: int, client=None):
    """One model call within its cost target. Returns parsed JSON or None."""
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    model = (llm.TIERS.get(tier) or [None])[0]
    if not model or llm.max_cost(model, msgs, max_tokens) > cost_target(con, purpose, cells):
        return None
    try:
        text = llm.chat(con, msgs, tier=tier, purpose=purpose, max_tokens=max_tokens, client=client)
    except llm.BudgetExceeded:
        return None
    if not text:
        return None
    m = re.search(r"\{.*\}|\[.*\]", text, re.S)
    try:
        return json.loads(m.group(0)) if m else None
    except json.JSONDecodeError:
        return None


def _slug(x: str) -> str:
    return re.sub(r"[^a-z0-9-]+", "-", str(x).lower()).strip("-")[:ANGLE_MAX]


def angles(con, offer: dict, n: int = 6, network: str = "", client=None) -> list[dict]:
    """New creative angles for an offer: [{"angle", "headline", "claims": [claim ids]}].

    offer = {"id", "package", "audience", "claims": {"c1": "Works in 50 US states", ...}}
    Every headline must use only listed claims; numbers must appear in a claim. The fallback returns
    generic angles with no claims, for a person to write."""
    claims = offer.get("claims") or {}
    k = cache_key("angles", "small", offer.get("id", ""), "", network, [offer, n])
    hit = _cached(con, k)
    if hit is not None:
        return hit
    sys_ = ("You write ad angles for an eSIM shop. Answer JSON only: {\"angles\": [{\"angle\": slug, \"headline\": text,"
            " \"claims\": [claim ids]}]}. Use only the listed claims. No prices, discounts or numbers unless a claim has them.")
    user = json.dumps({"offer": {k2: v for k2, v in offer.items() if k2 != "claims"}, "claims": claims, "count": n})
    raw = _ask(con, "angles", sys_, user, "small", 700, n, client)
    out = []
    claim_numbers = set().union(*[llm.numbers(t) for t in claims.values()]) if claims else set()
    for a in (raw or {}).get("angles", []) if isinstance(raw, dict) else []:
        if not isinstance(a, dict):
            continue
        slug, head, cl = _slug(a.get("angle", "")), str(a.get("headline", ""))[:HEADLINE_MAX * 2], a.get("claims") or []
        if not slug or not head or len(head) > HEADLINE_MAX or not isinstance(cl, list) or any(c not in claims for c in cl):
            continue
        if not llm.numbers(head) <= claim_numbers:
            continue
        out.append({"angle": slug, "headline": head, "claims": cl, "source": "model"})
    if not out:
        out = [{"angle": a, "headline": "", "claims": [], "source": "fallback"} for a in FALLBACK_ANGLES[:n]]
    out = out[:n]
    _store(con, k, "angles", out, load_settings(con)["ai"]["cache_days"])
    return out


def localise(con, text: str, locale: str, max_len: int | None = None, glossary: dict | None = None, client=None) -> dict:
    """Translate one ad string. {"text", "source": model|fallback|cache, "ok"}. Numbers must survive unchanged;
    glossary terms (brand names) must appear as given. The fallback keeps the original and marks it for a person."""
    max_len = max_len or max(len(text) + 10, int(len(text) * 1.3))
    k = cache_key("localise", "small", "", locale, "", [text, max_len, glossary or {}])
    hit = _cached(con, k)
    if hit is not None:
        return {**hit, "source": "cache"}
    sys_ = ("Translate the ad text. Answer JSON only: {\"text\": translation}. Keep every number, currency and brand"
            f" name exactly. At most {max_len} characters.")
    raw = _ask(con, "localise", sys_, json.dumps({"locale": locale, "text": text, "keep": glossary or {}}), "small", 300, 1, client)
    t = raw.get("text") if isinstance(raw, dict) else None
    ok = bool(t) and len(t) <= max_len and llm.numbers_preserved(text, t) and \
        all(v in t for v in (glossary or {}).values())
    out = {"text": t, "ok": True, "source": "model"} if ok else {"text": text, "ok": False, "source": "fallback"}
    if ok:
        _store(con, k, "localise", {"text": t, "ok": True}, load_settings(con)["ai"]["cache_days"])
    return out


def triage(con, terms: list[dict], client=None) -> list[dict]:
    """Label search terms: negative | keep | review. Rules first (off-brand words, zero-intent patterns); only the
    rest go to a model, in one cached call. Labels are suggestions for a person, never applied automatically."""
    s = load_settings(con)
    words = [w.lower() for w in s["off-brand"]["words"]]
    out, ask = [], []
    for t in terms:
        q = str(t.get("term", "")).lower()
        if any(re.search(rf"\b{re.escape(w)}\b", q) for w in words):
            out.append({"term": t["term"], "label": "negative", "why": "off-brand word", "source": "rules"})
        elif (t.get("conversions") or 0) > 0:
            out.append({"term": t["term"], "label": "keep", "why": "has converted", "source": "rules"})
        else:
            ask.append(t["term"])
    if ask:
        k = cache_key("triage", "small", "", "", "", sorted(ask))
        hit = _cached(con, k)
        if hit is None:
            raw = _ask(con, "triage", "Label search terms for an eSIM shop. Answer JSON only: {\"labels\": {term: "
                       "\"negative\"|\"keep\"|\"review\"}}.", json.dumps(ask), "small", 40 + 12 * len(ask), len(ask), client)
            lab = raw.get("labels") if isinstance(raw, dict) else None
            hit = {q: v for q, v in (lab or {}).items() if q in ask and v in ("negative", "keep", "review")}
            if hit:
                _store(con, k, "triage", hit, s["ai"]["cache_days"])
        for q in ask:
            lb = (hit or {}).get(q)
            out.append({"term": q, "label": lb or "review", "why": "model suggestion" if lb else "no rule matched",
                        "source": "model" if lb else "rules"})
    return out
