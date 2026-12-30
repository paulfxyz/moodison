"""Decision replay: run kill rules over past data, day by day, before trusting them with real money.

For every cell and every rule, find the first day the rule would have paused the cell, then compare
with what actually happened afterwards:
- false pause : the rule paused a cell whose full-period CPA was within its cap;
- missed loss : the rule never paused a cell that ended with a loss above one cap;
- profit impact: profit after ads the cell made after the pause day, negated
  (positive = the pause would have saved money; negative = it would have cost money).
Rules: "naive-2x" (2x cap with no sale, or CPA above 2x cap) and "bayes" (Moodison's posterior, with one-day maturation).
"""
from __future__ import annotations

from . import ledger, stats
from .config import load as load_settings
from .db import rows


def _naive(k, spend_matured, spend, cap):
    return (k == 0 and spend >= 2 * cap) or (k > 0 and spend / k >= 2 * cap)


def _bayes(s):
    sp = s["stats"]

    def rule(k, spend_matured, spend, cap):
        return stats.p_cpa_above(k, spend_matured, cap, prior_sales=sp["prior_sales"], prior_spend=sp["prior_spend_caps"] * cap) >= sp["kill_p"]
    return rule


def run(con, since: str | None = None, until: str | None = None) -> dict:
    s = load_settings(con)
    rules = {"naive-2x": _naive, "bayes": _bayes(s)}
    cells = {c["cell"]: c for c in rows(con, "select * from cells")}
    orders = [o for o in ledger.orders(con, since, until) if o["refund_share"] < 0.999]
    report = {k: {"pauses": 0, "false_pauses": 0, "missed_losses": 0, "profit_impact": 0.0, "cells": []} for k in rules}
    for cell, c in sorted(cells.items()):
        q = "select date, sum(spend) s from daily_metrics where cell=?"
        a = [cell]
        if since:
            q += " and date>=?"; a.append(since)
        if until:
            q += " and date<=?"; a.append(until)
        days = rows(con, q + " group by date order by date", a)
        if not days:
            continue
        cap = c["cpa_cap"]
        os_ = [o for o in orders if o["cell"] == cell]
        total_spend = sum(d["s"] for d in days)
        total_profit = sum(o["contribution"] for o in os_) - total_spend
        good = len(os_) > 0 and total_spend / len(os_) <= cap
        for name, rule in rules.items():
            cum, prev, paused_on = 0.0, 0.0, None
            for d in days:
                prev, cum = cum, cum + d["s"]
                k = sum(1 for o in os_ if o["date"] <= d["date"])
                if rule(k, prev, cum, cap):
                    paused_on = d["date"]
                    break
            r = report[name]
            row = {"cell": cell, "paused_on": paused_on, "full_period_cpa": round(total_spend / len(os_), 2) if os_ else None,
                   "cap": cap, "profit": round(total_profit, 2)}
            if paused_on:
                r["pauses"] += 1
                after_spend = sum(d["s"] for d in days if d["date"] > paused_on)
                after_contrib = sum(o["contribution"] for o in os_ if o["date"] > paused_on)
                impact = round(after_spend - after_contrib, 2)
                row["profit_impact"] = impact
                r["profit_impact"] = round(r["profit_impact"] + impact, 2)
                if good:
                    r["false_pauses"] += 1
                    row["verdict"] = "false pause"
                else:
                    row["verdict"] = "right pause"
            else:
                if total_profit < -cap:
                    r["missed_losses"] += 1
                    row["verdict"] = "missed loss"
                else:
                    row["verdict"] = "kept"
            r["cells"].append(row)
    return report
