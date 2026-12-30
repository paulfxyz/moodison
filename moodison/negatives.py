"""Negative-keyword mining: find words that show up in wasted searches far more often than in converting ones.

For every platform we split the last `days` of search terms into two piles by clicks:
- waste: terms with no conversion,
- converting: terms with at least one conversion.

For each n-gram (1 to `max_n` words) we count the clicks it carries in each pile and compute a log-odds ratio
with a small pseudo-count `prior` on every cell of the 2x2 table:

    lo = log((a+α)/(A-a+α)) - log((b+α)/(B-b+α)),  var = Σ 1/(cell+α),  z = lo / sqrt(var)

where a, b are the n-gram's waste and converting clicks and A, B the pile totals. The one-sided p-value
P(Z >= z) is corrected with Benjamini-Hochberg at q (default 0.10) across all n-grams with at least
`min_clicks` waste clicks. That controls the expected share of proposals that are not really waste.

Guard: an n-gram is never proposed if it appears (as a phrase) in any converting term with at least
`protect_conversions` conversions, or if it would block an enabled keyword. That protects converting
long-tail searches: "free" in "4th line free canada" is never blocked because that term sold.

Proposals are phrase-match, one shared list per platform, and are only suggestions: a person adds them.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict

from . import clock
from .checks.search import _tokens, blocks
from .db import rows, tx


def ngrams(term: str, max_n: int) -> set[str]:
    t = _tokens(term)
    return {" ".join(t[i:i + n]) for n in range(1, max_n + 1) for i in range(len(t) - n + 1)}


def _phi_upper(z: float) -> float:
    return 0.5 * math.erfc(z / math.sqrt(2))


def bh(pvals: list[float], q: float) -> list[bool]:
    """Benjamini-Hochberg step-up: which hypotheses are rejected at FDR q."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    k = 0
    for rank, i in enumerate(order, 1):
        if pvals[i] <= q * rank / m:
            k = rank
    keep = set(order[:k])
    return [i in keep for i in range(m)]


def bh_q(pvals: list[float]) -> list[float]:
    """Benjamini-Hochberg adjusted q-values (monotone): reject i at level q iff q_i <= q."""
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    q, run = [1.0] * m, 1.0
    for rank in range(m, 0, -1):
        i = order[rank - 1]
        run = min(run, pvals[i] * m / rank)
        q[i] = min(1.0, run)
    return q


def mine(con, s: dict, today: str | None = None) -> list[dict]:
    N = s["negative-mining"]
    today = today or clock.today(s["general"]["timezone"])
    since = clock.add_days(today, -N["days"])
    terms = rows(con, "select platform, campaign_id, term, sum(clicks) c, sum(spend) sp, sum(conversions) cv from search_terms"
                      " where date >= ? group by platform, campaign_id, term", (since,))
    kws = rows(con, "select platform, keyword from keywords where status='enabled'")
    alpha, max_n = float(N["prior"]), int(N["max_n"])
    out = []
    by_plat = defaultdict(list)
    for t in terms:
        by_plat[t["platform"]].append(t)
    # a phrase that sold on any platform is protected everywhere
    protected = {x for t in terms if t["cv"] and t["cv"] >= N["protect_conversions"] for x in ngrams(t["term"], max_n)}
    for plat, ts in by_plat.items():
        waste = defaultdict(lambda: [0, 0.0, set(), set()])
        conv = defaultdict(int)
        A = sum(t["c"] for t in ts if not t["cv"])
        B = sum(t["c"] for t in ts if t["cv"])
        for t in ts:
            g = ngrams(t["term"], max_n)
            for x in g:
                if t["cv"]:
                    conv[x] += t["c"]
                else:
                    w = waste[x]
                    w[0] += t["c"]; w[1] += t["sp"]; w[2].add(t["campaign_id"]); w[3].add(t["term"])
        # n-grams carried by exactly the same wasted terms are one hypothesis: keep the most specific (longest)
        best: dict = {}
        for x, w in waste.items():
            key = (frozenset(w[3]), conv.get(x, 0))
            if key not in best or (len(x.split()), x) > (len(best[key].split()), best[key]):
                best[key] = x
        cand = []
        for x in best.values():
            a, sp, camps, _ = waste[x]
            if a < N["min_clicks"] or not A:
                continue
            b = conv.get(x, 0)
            lo = math.log((a + alpha) / (A - a + alpha)) - math.log((b + alpha) / (B - b + alpha))
            var = 1 / (a + alpha) + 1 / (A - a + alpha) + 1 / (b + alpha) + 1 / (B - b + alpha)
            z = lo / math.sqrt(var)
            cand.append({"platform": plat, "ngram": x, "match_type": "phrase", "waste_clicks": a, "waste_spend": round(sp, 2),
                         "conv_clicks": b, "log_odds": round(lo, 3), "z": round(z, 2), "p": _phi_upper(z),
                         "campaigns": sorted(camps)})
        if not cand:
            continue
        qs = bh_q([c["p"] for c in cand])
        for c, qv in zip(cand, qs):
            c["q"] = round(qv, 6)
            c["p"] = round(c["p"], 5)
            if qv > N["q"]:
                continue
            if c["ngram"] in protected:
                c["blocked_by_guard"] = "appears in a converting search term"
            elif any(k["platform"] == plat and blocks(c["ngram"], "phrase", k["keyword"]) for k in kws):
                c["blocked_by_guard"] = "would block an enabled keyword"
            else:
                c["blocked_by_guard"] = None
            out.append(c)
    out.sort(key=lambda c: (c["blocked_by_guard"] is not None, -c["waste_spend"]))
    return out[: N["top"] * 3]


def store(con, found: list[dict]) -> int:
    t, n = clock.iso(), 0
    with tx(con):
        for c in found:
            if c["blocked_by_guard"]:
                continue
            con.execute("insert into negative_proposals(platform, ngram, match_type, waste_clicks, waste_spend, conv_clicks, log_odds,"
                        " p, q, campaigns, status, created_at) values(?,?,?,?,?,?,?,?,?,?, 'proposed', ?)"
                        " on conflict(platform, ngram, match_type) do update set waste_clicks=excluded.waste_clicks,"
                        " waste_spend=excluded.waste_spend, conv_clicks=excluded.conv_clicks, log_odds=excluded.log_odds,"
                        " p=excluded.p, q=excluded.q, campaigns=excluded.campaigns",
                        (c["platform"], c["ngram"], c["match_type"], c["waste_clicks"], c["waste_spend"], c["conv_clicks"],
                         c["log_odds"], c["p"], c["q"], json.dumps(c["campaigns"]), t))
            n += 1
    return n
