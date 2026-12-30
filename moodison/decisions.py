"""Kill / wait / hold / scale for every cell, with probability and the dollars needed for the next decision."""
from __future__ import annotations

from . import stats
from .checks.base import Ctx
from .config import load as load_settings


def cell_decisions(con, s: dict | None = None) -> list[dict]:
    s = s or load_settings(con)
    ctx = Ctx(con, s)
    out = []
    for cell, c in sorted(ctx.cells.items()):
        n = ctx.cell_numbers(cell)
        d = dict(ctx.decide(cell))          # the same decision the checks act on
        cvr = c.get("planning_cvr") or s["general"]["planning_cvr"]
        if not n["spend"]:
            d.update(decision="not started", reason="no spend yet")
        out.append({"cell": cell, "play": c["play"], "country": c["country"], "pack": c["pack"], "clicks": n["clicks"],
                    "contribution": round(n["contribution"], 2), "profit_after_ads": round(n["contribution"] - n["spend"], 2),
                    "ads_sales": n["ads_sales"], "ads_profit": round(n["ads_contribution"] - n["spend"], 2),
                    "affordable_cpc": round(stats.affordable_cpc(c["cpa_cap"], cvr), 2),
                    "cpc": round(n["spend"] / n["clicks"], 2) if n["clicks"] else None,
                    "lag_hours": round(ctx.lag_hours, 1), **d})
    return out
