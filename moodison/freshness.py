"""Data-freshness interlock.

Each feed (spend, orders, landing-page events, search terms) records its last successful sync.
A feed whose last attempt failed is stale too, however recent its last success.
A stale feed makes the checks that read it UNKNOWN: they raise nothing, resolve nothing, and no
performance-based change may execute. Old numbers must never look like healthy numbers.
"""
from __future__ import annotations

from . import clock
from .db import rows

# which feeds each kind of decision needs
PERFORMANCE_FEEDS = ("spend", "orders")


def mark(con, name: str, kind: str, ok: bool = True, error: str | None = None) -> None:
    t = clock.iso()
    if ok:
        con.execute("insert into feeds(name, kind, last_ok) values(?,?,?) on conflict(name) do update set kind=excluded.kind,"
                    " last_ok=excluded.last_ok", (name, kind, t))
    else:
        con.execute("insert into feeds(name, kind, last_error, last_error_at) values(?,?,?,?) on conflict(name) do update set"
                    " last_error=excluded.last_error, last_error_at=excluded.last_error_at", (name, kind, (error or "")[:300], t))


def limit_hours(kind: str, s: dict) -> float:
    f = s["data-freshness"]
    return {"api": f["api_hours"], "csv": f["csv_hours"], "webhook": f["webhook_hours"], "lp": f["lp_hours"]}.get(kind, f["api_hours"])


def status(con, s: dict) -> dict:
    """{feed: {kind, age_hours, limit_hours, fresh, last_error}} for every known feed."""
    out = {}
    for r in rows(con, "select * from feeds"):
        age = clock.hours_since(r["last_ok"])
        lim = limit_hours(r["kind"], s)
        failed_since = bool(r["last_error_at"] and r["last_ok"] and r["last_error_at"] >= r["last_ok"])
        out[r["name"]] = {"kind": r["kind"], "age_hours": None if age is None else round(age, 2), "limit_hours": lim,
                          "fresh": age is not None and age <= lim and not failed_since, "failed_since_ok": failed_since, "last_ok": r["last_ok"], "last_error": r["last_error"]}
    return out


def fresh(con, s: dict, feeds) -> tuple[bool, list[str]]:
    """True when every named feed exists and is fresh. Returns (ok, stale feed names)."""
    st = status(con, s)
    stale = [f for f in feeds if not (st.get(f) or {}).get("fresh")]
    return not stale, stale
