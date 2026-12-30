"""Self-calibration: does "P(cell is fine) = 3%" really mean 3 in 100?

Each night we keep one snapshot per cell and week: the posterior probability that the cell is fine
(`p_fine`, the kill lens) and the decision taken. Later, a snapshot is resolved from what happened next:

- the cell kept spending at least `resolve_caps` CPA caps of matured spend after the snapshot, and
- outcome = 1 ("fine") if the realised CPA on that later spend was at or below the cap.

Paused cells stop spending, so a kill can only be checked through the random holdouts: kill candidates
the engine deliberately kept alive. The realised false-kill rate is the share of resolved holdouts that
turned out fine. It is compared with the promised rate (the portfolio FDR q for kills) in the
"calibration certificate" printed in the brief.

Scores on resolved snapshots: Brier = mean (p - o)^2, log score = mean log(p if o else 1 - p) (p clipped
to [0.001, 0.999]), and a reliability table with `bins` equal-width bins of p.

Caveat: the outcome is a noisy label (a fine cell can still be unlucky over 3 caps), so a perfect model
does not score Brier 0. The table is for trend and gross miscalibration, not for fine tuning.
"""
from __future__ import annotations

import json
import math

from . import clock
from .db import one, rows, tx


def snapshot(con, ctx, full: dict) -> int:
    """Write at most one snapshot per cell per 7 days (correlated daily readings would overweight a cell)."""
    t, n = ctx.today, 0
    since = clock.add_days(t, -6)
    have = {r["cell"] for r in rows(con, "select distinct cell from decision_snapshots where date >= ?", (since,))}
    for cell, d in full["cells"].items():
        if cell in have or d.get("decision") == "inactive" or d.get("kill_error") is None:
            continue
        con.execute("insert or ignore into decision_snapshots(date, cell, family, p_fine, decision) values(?,?,?,?,?)",
                    (t, cell, "kill", float(d["kill_error"]), d["decision"]))
        n += 1
    return n


def resolve(con, s: dict, matured_until: str) -> int:
    C = s["calibration"]
    caps = {r["cell"]: r["cpa_cap"] for r in rows(con, "select cell, cpa_cap from cells")}
    n = 0
    for r in rows(con, "select * from decision_snapshots where outcome is null"):
        cap = caps.get(r["cell"])
        if not cap:
            continue
        a = one(con, "select coalesce(sum(spend),0) sp, coalesce(sum(ads_sales),0) k from cell_day where cell=? and date > ? and date <= ?",
                (r["cell"], r["date"], matured_until))
        if a["sp"] < C["resolve_caps"] * cap:
            continue
        outcome = 1 if a["k"] * cap >= a["sp"] else 0
        con.execute("update decision_snapshots set outcome=?, resolved_at=? where date=? and cell=? and family=?",
                    (outcome, clock.iso(), r["date"], r["cell"], r["family"]))
        n += 1
    return n


def scores(items: list[tuple[float, int]], bins: int = 5) -> dict:
    if not items:
        return {"n": 0, "brier": None, "log_score": None, "table": []}
    brier = sum((p - o) ** 2 for p, o in items) / len(items)
    ls = sum(math.log(min(max(p, 1e-3), 1 - 1e-3) if o else 1 - min(max(p, 1e-3), 1 - 1e-3)) for p, o in items) / len(items)
    table = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        sel = [(p, o) for p, o in items if lo <= p < hi or (b == bins - 1 and p == 1.0)]
        if sel:
            table.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": len(sel), "mean_p": round(sum(p for p, _ in sel) / len(sel), 3),
                          "observed": round(sum(o for _, o in sel) / len(sel), 3)})
    return {"n": len(items), "brier": round(brier, 4), "log_score": round(ls, 4), "table": table}


def beta_interval(k: int, n: int, level: float = 0.9) -> tuple[float, float]:
    """Jeffreys interval for a binomial share."""
    from .stats import _beta_ppf
    a = (1 - level) / 2
    lo = 0.0 if k == 0 else float(_beta_ppf(a, k + 0.5, n - k + 0.5))
    hi = 1.0 if k == n else float(_beta_ppf(1 - a, k + 0.5, n - k + 0.5))
    return lo, hi


def certificate(con, s: dict) -> dict:
    """Realised false-kill rate on resolved holdouts vs the promised rate (the kill FDR q)."""
    C = s["calibration"]
    promised = float(s["fdr"]["kill_q"])
    res = [(r["p_fine"], r["outcome"], r["decision"]) for r in rows(con, "select p_fine, outcome, decision from decision_snapshots"
                                                                         " where outcome is not null")]
    sc = scores([(p, o) for p, o, _ in res], C["bins"])
    hold = [o for _, o, d in res if d == "holdout"]
    k, n = sum(hold), len(hold)
    lo, hi = beta_interval(k, n) if n else (None, None)
    status = "not enough holdouts yet" if n < C["min_resolved"] else ("within promise" if lo <= promised else "above promise")
    return {**sc, "promised_false_kill": promised, "holdouts_resolved": n, "holdouts_fine": k,
            "realised_false_kill": round(k / n, 3) if n else None,
            "interval_90": [round(lo, 3), round(hi, 3)] if n else None, "status": status}


def run(con, ctx, full: dict) -> dict:
    """Nightly: snapshot, resolve, score. Stores one row per day in calibration_runs."""
    with tx(con):
        snapshot(con, ctx, full)
        resolve(con, ctx.s, ctx.matured_until())
    cert = certificate(con, ctx.s)
    with tx(con):
        con.execute("insert or replace into calibration_runs values(?,?,?,?,?,?,?,?,?)",
                    (ctx.today, cert["n"], cert["brier"], cert["log_score"], cert["promised_false_kill"],
                     cert["realised_false_kill"], cert["holdouts_resolved"], json.dumps(cert["table"]), clock.iso()))
    return cert
