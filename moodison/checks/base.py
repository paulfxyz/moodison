"""Check registry, the Finding type and the context every check reads from.

A check is a plain function `fn(ctx) -> list[Finding]`, registered with the feeds it reads.
When one of those feeds is stale the sweep marks the check UNKNOWN and does not run it.
`financial=True` marks checks whose critical findings bypass hysteresis (one confirmed reading is enough).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Callable

from .. import clock, ledger
from ..db import one, rows
from ..safety import today_state


@dataclass
class Finding:
    check_id: str
    severity: str                    # critical | warning | info
    target: str
    title: str
    detail: str
    platform: str = ""
    campaign_id: str = ""
    cell: str | None = None
    data: dict = field(default_factory=dict)
    # A change to stage when the finding is open: {"action", "campaign_ids", "params", "kind"}
    propose: dict | None = None

    @property
    def key(self) -> str:
        return f"{self.check_id}|{self.campaign_id or self.target}"


@dataclass
class Check:
    id: str
    label: str
    fn: Callable
    feeds: tuple = ("spend",)
    financial: bool = False
    action: str = "alert"            # alert | pause | budget | negative | exclusion | hold
    summary: str = ""


REGISTRY: dict[str, Check] = {}


def register(id: str, label: str, feeds=("spend",), financial=False, action="alert", summary=""):
    def deco(fn):
        REGISTRY[id] = Check(id, label, fn, tuple(feeds), financial, action, summary or (fn.__doc__ or "").strip().split("\n")[0])
        return fn
    return deco


class Ctx:
    """Read-only view of the data for one sweep. Cached per sweep."""

    def __init__(self, con, s: dict):
        self.con, self.s = con, s
        self.tz = s["general"]["timezone"]
        self.today = clock.today(self.tz)
        self.yesterday = clock.add_days(self.today, -1)
        self.now = clock.now()
        self._cache: dict = {}

    def q(self, sql, args=()):
        return rows(self.con, sql, args)

    def one(self, sql, args=()):
        return one(self.con, sql, args)

    @property
    def cells(self) -> dict:
        if "cells" not in self._cache:
            self._cache["cells"] = {c["cell"]: c for c in self.q("select * from cells")}
        return self._cache["cells"]

    @property
    def campaigns(self) -> list[dict]:
        if "camps" not in self._cache:
            self._cache["camps"] = today_state(self.con, self.s)
        return self._cache["camps"]

    def campaigns_of(self, cell: str, active_only=True) -> list[dict]:
        if "camps_by_cell" not in self._cache:
            by: dict = {}
            for c in self.campaigns:
                by.setdefault(c["cell"], []).append(c)
            self._cache["camps_by_cell"] = by
        return [c for c in self._cache["camps_by_cell"].get(cell, [])
                if not active_only or c["status"] in ("active", "enabled")]

    def snaps_today(self) -> dict:
        if "snaps" not in self._cache:
            by: dict = {}
            for r in self.q("select * from snapshots where date=? order by campaign_id, ts", (self.today,)):
                by.setdefault(r["campaign_id"], []).append(r)
            self._cache["snaps"] = by
        return self._cache["snaps"]

    @property
    def orders(self) -> list[dict]:
        if "orders" not in self._cache:
            self._cache["orders"] = ledger.orders(self.con)
        return self._cache["orders"]

    @property
    def lag_hours(self) -> float:
        if "lag" not in self._cache:
            self._cache["lag"] = ledger.lag_hours(self.con, self.s)
        return self._cache["lag"]

    def matured_until(self) -> str:
        """Last reporting day whose clicks are older than the P90 purchase lag (whole days)."""
        import datetime as dt
        cutoff = clock.now() - dt.timedelta(hours=self.lag_hours)
        # day D is matured when D + 1 day (its end) is before the cutoff
        return clock.add_days(clock.local_date(cutoff, self.tz), -1)

    @property
    def orders_by_cell(self) -> dict:
        if "obc" not in self._cache:
            by: dict = {}
            for o in self.orders:
                by.setdefault(o["cell"], []).append(o)
            self._cache["obc"] = by
        return self._cache["obc"]

    def decide(self, cell: str) -> dict:
        """The one kill / wait / hold / scale decision for a cell, shared by the checks and the dashboard.

        Uses ad-attributed sales only. Scale also needs a profit after ads above zero (the profit gate).
        When portfolio pooling is on (settings.pooling.enabled) the portfolio decision replaces this one.
        """
        key = ("decide", cell)
        if key in self._cache:
            return self._cache[key]
        from .. import stats
        if self.s["pooling"]["enabled"]:
            pf = self.portfolio
            if cell in pf:
                self._cache[key] = pf[cell]
                return pf[cell]
        c = self.cells[cell]
        n = self.cell_numbers(cell)
        sp = self.s["stats"]
        d = stats.cpa_decision(n["ads_sales"], n["matured_spend"], n["spend"], c["cpa_cap"], kill_p=sp["kill_p"],
                               scale_p=sp["scale_p"], scale_min_sales=sp["scale_min_sales"], prior_sales=sp["prior_sales"],
                               prior_spend_caps=sp["prior_spend_caps"],
                               financial_stop_caps=self.s["bayes-kill"]["financial_stop_caps"])
        fs = self.s["bayes-kill"]["financial_stop_caps"]
        if d["decision"] not in ("kill",) and n["ads_sales"] == 0 and n["matured_spend"] >= fs * c["cpa_cap"]:
            d = {**d, "decision": "budget_exhausted", "reason": f"{fs:g}x the cap spent (matured) with no ad sale"}
        if d["decision"] == "scale" and n["ads_contribution"] - n["spend"] <= 0:
            d = {**d, "decision": "hold", "reason": "under the cap but no profit after ads yet (profit gate)"}
        d["method"] = "single-cell"
        self._cache[key] = d
        return d

    @property
    def portfolio(self) -> dict:
        if "portfolio" not in self._cache:
            from ..portfolio import decisions as pdec
            self._cache["portfolio"] = pdec(self)
        return self._cache["portfolio"]

    def all_numbers(self) -> dict:
        """Spend (total and matured), clicks, sales and contribution for every cell, in one grouped read
        of the incremental `cell_day` facts (see facts.py)."""
        if "allnum" not in self._cache:
            from .. import facts
            facts.refresh(self.con, self.s)
            mu = self.matured_until()
            out = {}
            for r in self.q("""select cell, sum(spend) s, sum(clicks) c,
                                      sum(case when date<=? then spend else 0 end) ms, sum(case when date<=? then clicks else 0 end) mc,
                                      sum(sales) sales, sum(orders) orders, sum(contribution) con,
                                      sum(ads_sales) asales, sum(ads_contribution) acon
                               from cell_day group by cell""", (mu, mu)):
                out[r["cell"]] = {"spend": r["s"] or 0.0, "clicks": r["c"] or 0, "matured_spend": r["ms"] or 0.0,
                                  "matured_clicks": r["mc"] or 0, "sales": int(r["sales"] or 0), "orders": int(r["orders"] or 0),
                                  "contribution": r["con"] or 0.0,
                                  # kill and scale judge ad spend on ad sales only: a partner or organic order
                                  # in the same cell must not keep a losing ad campaign alive
                                  "ads_sales": int(r["asales"] or 0), "ads_contribution": r["acon"] or 0.0}
            self._cache["allnum"] = out
        return self._cache["allnum"]

    def cell_numbers(self, cell: str) -> dict:
        """Spend (total and matured), clicks, sales and contribution for one cell."""
        return self.all_numbers().get(cell) or {"spend": 0.0, "clicks": 0, "matured_spend": 0.0, "matured_clicks": 0, "sales": 0,
                                                "orders": 0, "contribution": 0.0, "ads_sales": 0, "ads_contribution": 0.0}
