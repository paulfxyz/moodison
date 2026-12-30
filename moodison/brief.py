"""The daily brief. Three questions, answered from ledger numbers:
1. How much cash did we actually risk?
2. Which acquisition sources made contribution?
3. Which decisions have enough evidence to justify another dollar?
A model may polish the wording (optional); it may not change a number.
"""
from __future__ import annotations

from . import brain, clock, freshness, ledger, llm
from .config import load as load_settings
from .db import rows
from .decisions import cell_decisions
from .safety import exposure


def _n(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _m(x) -> str:
    if x is None:
        return "n/a"
    return f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}"


def _v03(con, s: dict, d0: str) -> list[str]:
    """Calibration certificate, loss-contract receipts, mined negatives and upcoming moments."""
    from . import calibration, contracts, moments
    L = ["", "## Calibration certificate"]
    c = calibration.certificate(con, s)
    if c["holdouts_resolved"]:
        lo, hi = c["interval_90"]
        L.append(f"- Promised false-kill rate {c['promised_false_kill']:.0%}; realised {c['realised_false_kill']:.0%} on "
                 f"{c['holdouts_resolved']} resolved holdout(s) (90% interval {lo:.0%}-{hi:.0%}): {c['status']}.")
    else:
        L.append(f"- Promised false-kill rate {c['promised_false_kill']:.0%}; no holdout has resolved yet, so it is not measured.")
    if c["n"]:
        L.append(f"- {c['n']} resolved prediction(s): Brier {c['brier']:.3f}, log score {c['log_score']:.3f}.")
    rc = [r for r in contracts.receipts(con, 5) if r["receipt"]]
    if rc:
        L += ["", "## Loss contract receipts"]
        for r in rc:
            x = r["receipt"]
            L.append(f"- {r['cell']}: ${r['old_budget']:.2f} -> ${r['new_budget']:.2f}/day, reserved risk {_m(r['risk_r'])}, "
                     f"predicted {_m(r['predicted_p50'])}, realised {_m(r['realised'])}: "
                     f"{'inside' if x.get('inside_contract') else 'outside'} the contract.")
    negs = rows(con, "select platform, ngram, waste_spend, q from negative_proposals where status='proposed' order by waste_spend desc limit 5")
    if negs:
        L += ["", "## Negative keywords to review"]
        L += [f"- {n['platform']}: \"{n['ngram']}\" ({_m(n['waste_spend'])} wasted, q={n['q']:.3f})" for n in negs]
    soon = [m for m in moments.all_(con) if moments.status(m, d0) != "ended" and m["start"] <= clock.add_days(d0, 30)]
    if soon:
        L += ["", "## Moments in the next 30 days"]
        L += [f"- {m['label'] or m['id']} ({m['country']}): {m['start']} to {m['end']}, {moments.status(m, d0)}" for m in soon]
    return L


def build(con, polish: bool = False) -> dict:
    s = load_settings(con)
    tz = s["general"]["timezone"]
    d0 = clock.today(tz)
    y = clock.add_days(d0, -1)
    led = ledger.summary(con)
    yd = ledger.summary(con, y, y)
    ex = exposure(con, s)
    dec = cell_decisions(con, s)
    fr = freshness.status(con, s)
    open_crit = rows(con, "select title from findings where status='open' and severity='critical' order by last_seen desc")
    staged = rows(con, "select id, action, target, reason from proposals where status='staged'")
    L = [f"# Moodison daily brief, {d0}", ""]
    stale = [k for k, v in fr.items() if not v["fresh"]]
    if stale:
        L += [f"Data warning: {', '.join(stale)} feed(s) are stale. Numbers below may be incomplete; performance changes are blocked.", ""]
    L += ["## 1. Cash risked",
          f"- Yesterday: {_m(yd['spend'])} ad spend. To date: {_m(led['spend'])} ad spend and {_m(led['flat_fees'])} flat partner fees."]
    w = ex["levels"].get(f"window:{ex['window']}") if ex["window"] else None
    if w:
        L.append(f"- Window {ex['window']}: {_m(w['exposure'])} at risk of a {_m(w['cap'])} cap ({w['share']:.0%}), "
                 f"counting {_m(w['lag'])} reporting lag and {_m(w['possible_today'])} still possible today.")
    hot = [(k, e) for k, e in ex["levels"].items() if e["share"] and e["share"] >= s["exposure-guard"]["warn"] and not k.startswith("window:")]
    for k, e in hot[:5]:
        L.append(f"- {k} at {e['share']:.0%} of its cap.")
    L += ["", "## 2. Sources that made contribution",
          f"- All orders: {led['orders']} orders, contribution {_m(led['contribution'])}, profit after acquisition {_m(led['profit_after_acquisition'])}."]
    for c in sorted(led["channels"], key=lambda c: -(c["profit"] or 0)):
        if c["orders"] or c["acquisition_cost"]:
            L.append(f"- {c['channel']}: {_n(c['orders'], 'order')}, cost {_m(c['acquisition_cost'])}, profit {_m(c['profit'])}.")
    if led["held_commissions"]:
        L.append(f"- {len(led['held_commissions'])} commission(s) held for paid-click and partner-code collisions.")
    L += ["", "## 3. Decisions with enough evidence"]
    ready = [d for d in dec if d["decision"] in ("kill", "scale")]
    for d in ready:
        extra = ""
        if d["decision"] == "kill" and d.get("kill_regret") is not None:
            extra = f" Priced regret if wrong: {_m(d['kill_regret'])}."
        L.append(f"- {d['cell']} ({d['play']}): {d['decision'].upper()}, {d['reason']}.{extra}")
    if not ready:
        L.append("- None yet. No cell has enough evidence to kill or scale.")
    waits = [d for d in dec if d["decision"] in ("wait", "hold")]
    for d in waits[:8]:
        nxt = (f"{_m(d['dollars_to_next'])} more matured spend with no sale reaches the kill line"
               if d.get("dollars_to_next") is not None else "the kill line is out of reach at this budget")
        L.append(f"- {d['cell']}: {d['decision']} ({_n(d['sales'], 'sale')}, {_m(d['spend'])} spent); {nxt}; "
                 f"{_n(d.get('sales_to_scale', 0), 'more sale')} needed to consider scaling.")
    L += _v03(con, s, d0)
    if open_crit or staged:
        L += ["", "## Needs you"]
        L += [f"- Critical: {f['title']}" for f in open_crit[:8]]
        L += [f"- Approve or reject #{p['id']}: {p['action']} {p['target']} ({p['reason']})" for p in staged[:8]]
    text = "\n".join(L)
    how = "rules"
    if polish:
        text, how = llm.polish(con, text, brain.skill("daily-brief"))
    return {"date": d0, "markdown": text, "written_by": how}
