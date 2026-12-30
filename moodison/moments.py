"""Moment calendar: travel moments (holidays, ski week, a big match) with a country and a start/end date.

- Pooling: `moment` is one of the grouping dimensions, so cells for the same moment share evidence
  (a slow "ski-week" month pulls every ski-week cell's prior down a little).
- Auto-retire: once a moment has ended, its live cells are marked `retiring` and the "moment-ended" check
  proposes pausing their campaigns (a person approves, like any pause).
- Factory drafts: `draft_days_before` days before a moment starts, a template linked to the moment is
  drafted as a batch for that moment only, so the cells are ready for review in time. Drafting never
  launches anything: a batch still needs approval.

A moment with country '*' applies to every country.
"""
from __future__ import annotations

import json

from . import clock
from .db import one, rows, tx


def upsert(con, id: str, start: str, end: str, country: str = "*", type: str = "holiday", label: str = "",
           template_id: str = "") -> None:
    if end < start:
        raise ValueError("a moment must end on or after its start")
    with tx(con):
        con.execute("insert into moments(id, country, start, end, type, label, template_id) values(?,?,?,?,?,?,?)"
                    " on conflict(id) do update set country=excluded.country, start=excluded.start, end=excluded.end,"
                    " type=excluded.type, label=excluded.label, template_id=excluded.template_id",
                    (id, country, start, end, type, label, template_id))


def all_(con) -> list[dict]:
    return rows(con, "select * from moments order by start")


def status(m: dict, today: str) -> str:
    return "upcoming" if today < m["start"] else ("live" if today <= m["end"] else "ended")


def _applies(m: dict, cell: dict) -> bool:
    return (cell.get("moment") or "") == m["id"] and m["country"] in ("*", "", cell.get("country") or "")


def ended_cells(con, today: str) -> list[dict]:
    """Live cells whose moment has ended."""
    ms = [m for m in all_(con) if status(m, today) == "ended"]
    out = []
    for c in rows(con, "select * from cells where coalesce(moment,'') != '' and coalesce(state,'live') not in ('retired','retiring')"):
        m = next((m for m in ms if _applies(m, c)), None)
        if m:
            out.append({**c, "moment_end": m["end"]})
    return out


def retire_ended(con, today: str) -> list[str]:
    """Mark the cells of ended moments as retiring (their campaigns get pause proposals from the check)."""
    cells = [c["cell"] for c in ended_cells(con, today)]
    if cells:
        with tx(con):
            con.executemany("update cells set state='retiring' where cell=?", [(c,) for c in cells])
    return cells


def due_drafts(con, today: str, days_before: int) -> list[dict]:
    """Moments starting within `days_before` days that have a template and no batch drafted for them yet."""
    out = []
    for m in all_(con):
        if not m["template_id"] or status(m, today) != "upcoming":
            continue
        if clock.add_days(m["start"], -days_before) > today:
            continue
        if one(con, "select 1 from batches where template_id=? and coalesce(moment,'')=?", (m["template_id"], m["id"])):
            continue
        out.append(m)
    return out


def draft_for(con, m: dict, actor: str = "moments") -> dict | None:
    """Draft the moment's template restricted to that moment (and its country, unless '*')."""
    from . import factory
    t = one(con, "select body from templates where id=? order by version desc limit 1", (m["template_id"],))
    if not t:
        return None
    body = json.loads(t["body"])
    body.setdefault("axes", {})["moment"] = [m["id"]]
    if m["country"] not in ("*", ""):
        body["axes"]["country"] = [m["country"]]
    r = factory.build_batch(con, body, actor=actor)
    if r.get("batch_id"):
        with tx(con):
            con.execute("update batches set moment=? where id=?", (m["id"], r["batch_id"]))
    return r


def run(con, s: dict, today: str | None = None) -> dict:
    """Nightly bookkeeping: retire cells of ended moments, draft batches for upcoming ones."""
    M = s["moments"]
    today = today or clock.today(s["general"]["timezone"])
    retired = retire_ended(con, today) if M["retire_after_end"] else []
    drafted = []
    for m in due_drafts(con, today, M["draft_days_before"]):
        r = draft_for(con, m)
        if r and r.get("batch_id"):
            drafted.append({"moment": m["id"], "batch": r["batch_id"], "cells": r.get("cells")})
    return {"retiring": retired, "drafted": drafted}
