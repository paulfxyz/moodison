"""Time helpers. Everything is stored in UTC; reporting days use the configured time zone.

Tests and replays freeze the clock with `clock.freeze(dt)`.
"""
from __future__ import annotations

import datetime as dt
from zoneinfo import ZoneInfo

_frozen: dt.datetime | None = None


def freeze(when: dt.datetime | None) -> None:
    global _frozen
    _frozen = when.astimezone(dt.timezone.utc) if when else None


def now() -> dt.datetime:
    return _frozen or dt.datetime.now(dt.timezone.utc)


def iso(t: dt.datetime | None = None) -> str:
    return (t or now()).astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def parse(s: str) -> dt.datetime:
    t = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    return t if t.tzinfo else t.replace(tzinfo=dt.timezone.utc)


def local_date(t: dt.datetime | str, tz: str) -> str:
    """The reporting day of a UTC moment, in the account time zone."""
    if isinstance(t, str):
        t = parse(t)
    return t.astimezone(ZoneInfo(tz)).date().isoformat()


def today(tz: str) -> str:
    return local_date(now(), tz)


def day_fraction(tz: str) -> float:
    """Share of the local reporting day that has passed (never below 1/24)."""
    n = now().astimezone(ZoneInfo(tz))
    return max((n.hour * 60 + n.minute) / 1440, 1 / 24)


def add_days(date: str, n: int) -> str:
    return (dt.date.fromisoformat(date) + dt.timedelta(days=n)).isoformat()


def hours_since(ts: str | None) -> float | None:
    if not ts:
        return None
    return (now() - parse(ts)).total_seconds() / 3600
