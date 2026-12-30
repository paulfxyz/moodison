"""CSV import: daily spend rows and search terms, for any network (or when an API is down).

Spend columns (header names are case-insensitive; extra columns are ignored):
  date, platform, campaign_id, campaign, cell, spend, impressions, clicks, [conversions, status, daily_budget]
Search-term columns:
  date, platform, campaign_id, term, clicks, impressions, spend, [conversions, cell]
CSV data is read-only: changes go through a person. Its freshness limit is the CSV one (24h by default).
"""
from __future__ import annotations

import csv as _csv
import io

from .. import clock, freshness
from ..cells import cell_from_name
from .base import Adapter


def _num(v, cast=float, default=0):
    try:
        return cast(str(v).replace("$", "").replace(",", "").strip() or default)
    except ValueError:
        return default


def _reader(text: str):
    r = _csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    for row in r:
        yield {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}


def import_spend(con, text: str) -> int:
    n = 0
    for r in _reader(text):
        if not r.get("date"):
            continue
        cid = r.get("campaign_id") or r.get("campaign") or ""
        name = r.get("campaign") or cid
        plat = (r.get("platform") or "").lower()
        cell = r.get("cell") or cell_from_name(name)
        con.execute("insert or replace into daily_metrics(date, campaign_id, platform, cell, spend, impressions, clicks,"
                    " platform_conversions) values(?,?,?,?,?,?,?,?)",
                    (r["date"], cid, plat, cell, _num(r.get("spend")), _num(r.get("impressions"), int),
                     _num(r.get("clicks"), int), _num(r.get("conversions"))))
        con.execute("insert into campaigns(id, platform, name, cell, status, daily_budget, budget_type, updated_at)"
                    " values(?,?,?,?,?,?,?,?) on conflict(id) do update set name=excluded.name, cell=excluded.cell,"
                    " status=coalesce(nullif(excluded.status,''), campaigns.status),"
                    " daily_budget=coalesce(excluded.daily_budget, campaigns.daily_budget), updated_at=excluded.updated_at",
                    (cid, plat, name, cell, (r.get("status") or "").lower(),
                     _num(r.get("daily_budget"), float, None) if r.get("daily_budget") else None, "daily", clock.iso()))
        n += 1
    if n:
        freshness.mark(con, "spend", "csv")
    return n


def import_search_terms(con, text: str) -> int:
    n = 0
    for r in _reader(text):
        if not r.get("term") or not r.get("date"):
            continue
        con.execute("insert or replace into search_terms values(?,?,?,?,?,?,?,?,?)",
                    (r["date"], (r.get("platform") or "").lower(), r.get("campaign_id") or r.get("campaign") or "",
                     r["term"].lower(), _num(r.get("clicks"), int), _num(r.get("impressions"), int),
                     _num(r.get("spend")), _num(r.get("conversions")), r.get("cell") or None))
        n += 1
    if n:
        freshness.mark(con, "search_terms", "csv")
    return n


class CsvAdapter(Adapter):
    """Read-only: campaigns come from the imported rows. Every change is manual."""

    name = "csv"
    feed_kind = "csv"

    def __init__(self, con):
        self.con = con

    def read_campaigns(self, date_from, date_to):
        from .demo import DemoAdapter
        return DemoAdapter(self.con).read_campaigns(date_from, date_to)

    def get_campaign(self, campaign_id, date=None):
        from .demo import DemoAdapter
        return DemoAdapter(self.con).get_campaign(campaign_id)
