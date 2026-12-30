"""Network adapters and the sync step that turns adapter reads into stored snapshots."""
from __future__ import annotations

from .. import clock, freshness
from ..cells import resolve
from .base import Adapter, CampaignState, ChangeResult, NotSupported, SearchTermRow


def get(con, s: dict) -> Adapter:
    name = s["general"]["adapter"]
    if name == "zernio":
        from .zernio import ZernioAdapter
        return ZernioAdapter()
    if name == "csv":
        from .csv import CsvAdapter
        return CsvAdapter(con)
    from .demo import DemoAdapter
    return DemoAdapter(con)


def fx_rate(con, currency: str | None, date: str, base: str) -> float | None:
    """Rate that turns one unit of `currency` into the base currency on `date` (latest on or before it)."""
    if not currency or currency == base:
        return 1.0
    r = con.execute("select rate from fx_rates where currency=? and date<=? order by date desc limit 1", (currency, date)).fetchone()
    return r["rate"] if r else None


def _upsert_daily(con, d: str, c: CampaignState, cell: str | None, rate: float) -> None:
    # named columns: a restated day must not wipe columns this read does not carry (lost_is_*)
    con.execute("insert into daily_metrics(date, campaign_id, platform, cell, spend, impressions, clicks, platform_conversions)"
                " values(?,?,?,?,?,?,?,?) on conflict(date, campaign_id) do update set platform=excluded.platform,"
                " cell=excluded.cell, spend=excluded.spend, impressions=excluded.impressions, clicks=excluded.clicks,"
                " platform_conversions=excluded.platform_conversions",
                (d, c.id, c.platform, cell, round(c.spend * rate, 4), c.impressions, c.clicks, c.conversions))


def sync(con, adapter: Adapter, s: dict) -> int:
    """Read today's campaigns (and the last 7 days for reach), store a snapshot, refresh daily rows.

    The last `sync.restate_days` days are read again one by one: networks restate yesterday's spend.
    Spend in another currency is converted at the stored rate for metrics; budget changes on such
    campaigns are blocked by the safety kernel. A failed read marks the spend feed as failed; it never
    writes zeros.
    """
    if adapter.name in ("demo", "csv"):
        return 0  # data already local
    tz = s["general"]["timezone"]
    base = s["general"]["currency"]
    d0 = clock.today(tz)
    d7 = clock.add_days(d0, -6)
    try:
        week = {c.id: c for c in adapter.read_campaigns(d7, d0)}
        now_rows = adapter.read_campaigns(d0, d0)
        past = {}
        for i in range(1, int(s["sync"]["restate_days"]) + 1):
            d = clock.add_days(d0, -i)
            past[d] = adapter.read_campaigns(d, d)
    except Exception as e:  # noqa: BLE001 - any network failure means "unknown", not "zero"
        freshness.mark(con, "spend", adapter.feed_kind, ok=False, error=f"{type(e).__name__}: {e}")
        raise
    ts = clock.iso()
    stored = {r["id"]: r["cell"] for r in con.execute("select id, cell from campaigns")}
    cells: dict = {}
    for c in now_rows:
        cell = resolve(con, c.id, c.name, stored.get(c.id))
        cells[c.id] = cell
        rate = fx_rate(con, c.currency, d0, base)
        w = week.get(c.id)
        con.execute("insert into campaigns(id, platform, account, name, cell, status, daily_budget, budget_type, currency, updated_at)"
                    " values(?,?,?,?,?,?,?,?,?,?) on conflict(id) do update set platform=excluded.platform, name=excluded.name,"
                    " account=excluded.account, cell=excluded.cell, status=excluded.status, daily_budget=excluded.daily_budget,"
                    " budget_type=excluded.budget_type, currency=excluded.currency, updated_at=excluded.updated_at",
                    (c.id, c.platform, c.account, c.name, cell, c.status, c.daily_budget, c.budget_type, c.currency, ts))
        if rate is None:
            freshness.mark(con, "spend", adapter.feed_kind, ok=False, error=f"no fx rate for {c.currency}")
            continue
        con.execute("insert into snapshots values(?,?,?,?,?,?,?,?,?,?)",
                    (ts, d0, c.id, c.status, c.daily_budget, round(c.spend * rate, 4), c.impressions, c.clicks,
                     w.reach if w else 0, w.impressions if w else 0))
        _upsert_daily(con, d0, c, cell, rate)
    for d, rs in past.items():
        for c in rs:
            rate = fx_rate(con, c.currency, d, base)
            if rate is not None:
                _upsert_daily(con, d, c, cells.get(c.id) or resolve(con, c.id, c.name, stored.get(c.id)), rate)
    freshness.mark(con, "spend", adapter.feed_kind)
    return len(now_rows)


__all__ = ["Adapter", "CampaignState", "ChangeResult", "NotSupported", "SearchTermRow", "get", "sync"]
