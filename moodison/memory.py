"""Experiment memory: every test, its evidence and its decision, so a failed idea is not paid for twice.

Before a new test is stored, Moodison compares it with past tests on play, angle, geo and offer
(token overlap, weighted) and warns when it resembles one that was killed or failed.
"""
from __future__ import annotations

import json
import re

from . import clock
from .db import one, rows

FAILED = {"kill", "killed", "failed", "inconclusive-loss", "stopped"}
WEIGHTS = {"play": 0.35, "angle": 0.25, "geo": 0.25, "offer": 0.15}
FIELDS = ("hypothesis", "cell", "play", "angle", "geo", "offer", "start", "end", "spend", "sales", "posterior", "decision", "tags", "notes")


def _tok(s: str | None) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", (s or "").lower()))


def similarity(a: dict, b: dict) -> float:
    score = 0.0
    for f, w in WEIGHTS.items():
        x, y = _tok(a.get(f)), _tok(b.get(f))
        if x or y:
            score += w * (len(x & y) / len(x | y) if x | y else 0)
    return round(score, 3)


def similar_failures(con, exp: dict, threshold: float = 0.6) -> list[dict]:
    out = []
    for e in rows(con, "select * from experiments"):
        if (e["decision"] or "").lower() in FAILED:
            sim = similarity(exp, e)
            if sim >= threshold:
                out.append({**e, "similarity": sim})
    return sorted(out, key=lambda e: -e["similarity"])


def add(con, exp: dict, force: bool = False) -> dict:
    """Store a test. Returns {"id"} or {"warning", "similar"} when it repeats a failure (pass force=True to store anyway)."""
    sim = similar_failures(con, exp)
    if sim and not force:
        return {"warning": f"Looks like {len(sim)} failed test(s): " + "; ".join(
            f"#{e['id']} {e['play'] or ''} {e['geo'] or ''} ({e['decision']}, ${e['spend']:.0f}, {e['sales']} sales)" for e in sim[:3]),
            "similar": sim}
    vals = {f: exp.get(f) for f in FIELDS}
    if isinstance(vals["posterior"], dict):
        vals["posterior"] = json.dumps(vals["posterior"])
    vals["decision"] = vals["decision"] or "running"
    con.execute(f"insert into experiments({', '.join(FIELDS)}, created_at) values({', '.join('?' * len(FIELDS))}, ?)",
                (*[vals[f] if vals[f] is not None else ("" if f not in ("spend", "sales") else 0) for f in FIELDS], clock.iso()))
    return {"id": con.execute("select last_insert_rowid()").fetchone()[0], "similar": sim}


def decide(con, exp_id: int, decision: str, spend: float | None = None, sales: int | None = None, posterior: dict | None = None,
           notes: str = "") -> dict | None:
    con.execute("update experiments set decision=?, spend=coalesce(?, spend), sales=coalesce(?, sales), posterior=coalesce(?, posterior),"
                " end=coalesce(nullif(end,''), ?), notes=trim(notes || ' ' || ?) where id=?",
                (decision, spend, sales, json.dumps(posterior) if posterior else None, clock.today("UTC"), notes, exp_id))
    return one(con, "select * from experiments where id=?", (exp_id,))


def list_all(con) -> list[dict]:
    return rows(con, "select * from experiments order by id desc")
