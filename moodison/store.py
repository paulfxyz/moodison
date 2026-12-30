"""Storage interface: the reads and writes a portfolio-sized sweep needs, behind one protocol.

SQLite (WAL) is the only implementation and is enough to about 50,000 cells on one machine (see
docs/scale.md for timings). Past that, the plan is two stores behind this same protocol:

- Postgres for state that needs transactions: campaigns, proposals, reservations, batches, jobs, audit.
- ClickHouse (or DuckDB over Parquet) for append-only facts: daily_metrics, snapshots, order facts,
  search terms, and the `cell_day` roll-up as a materialised view.

Callers that use `Store` instead of raw SQL can move without changes. Today the sweep, checks and
portfolio still use the SQLite connection directly; new code should prefer this interface.
"""
from __future__ import annotations

from typing import Iterable, Protocol

from .db import rows, tx


class Store(Protocol):
    def cell_days(self, since: str | None = None) -> list[dict]:
        """(cell, date, spend, clicks, orders, sales, contribution, ads_sales, ads_contribution)."""

    def cell_totals(self, matured_until: str) -> dict[str, dict]:
        """Per-cell sums, total and matured, in one grouped read."""

    def campaigns(self) -> list[dict]: ...

    def put_daily_metrics(self, rows_: Iterable[tuple]) -> int: ...

    def open_findings(self) -> list[dict]: ...


class SqliteStore:
    """The default store, on the existing connection."""

    def __init__(self, con):
        self.con = con

    def cell_days(self, since=None):
        if since:
            return rows(self.con, "select * from cell_day where date>=?", (since,))
        return rows(self.con, "select * from cell_day")

    def cell_totals(self, matured_until):
        out = {}
        for r in rows(self.con, """select cell, sum(spend) spend, sum(clicks) clicks,
                                          sum(case when date<=? then spend else 0 end) matured_spend,
                                          sum(sales) sales, sum(ads_sales) ads_sales, sum(contribution) contribution,
                                          sum(ads_contribution) ads_contribution
                                   from cell_day group by cell""", (matured_until,)):
            out[r.pop("cell")] = r
        return out

    def campaigns(self):
        return rows(self.con, "select * from campaigns")

    def put_daily_metrics(self, rows_):
        n = 0
        with tx(self.con):
            for r in rows_:
                self.con.execute("insert or replace into daily_metrics values(?,?,?,?,?,?,?,?,?,?)", r)
                n += 1
        return n

    def open_findings(self):
        return rows(self.con, "select * from findings where status='open'")
