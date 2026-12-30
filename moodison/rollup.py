"""Finding roll-ups: turn 10,000 findings into a handful of decisions.

1. Bucket open findings by (check, proposed action, severity).
2. Inside a bucket, look for slices of one or two dimensions (package, country, network, angle, moment,
   audience, language) that explain it: at least `min_cells` cells, the slice covers at least `coverage`
   of the slice's cells portfolio-wide, and the bucket is at least `lift` times more common in the slice
   than overall. Pick slices greedily by dollars at risk; each finding joins exactly one group.
3. What no slice explains stays as a bucket-wide card when it is big enough, otherwise "unclustered".
4. Cap-critical findings (exposure, freshness, tracking) always get their own card.
5. At most `max_cards` cards, plus one overflow card.

A group's manifest hash covers every child change (proposal id, action, before, after). Approving a group
must quote that hash, and every child still passes through safety.approve one by one, so a group can
never do what its children could not.
"""
from __future__ import annotations

import hashlib
import itertools
import json

from . import clock
from .db import one, rows, tx

DIMS = ("package", "country", "network", "angle", "moment", "audience", "language")
CAP_CRITICAL = {"exposure-guard", "data-freshness", "tracking-break", "purchase-reconciliation"}
DEFAULTS = {"min_cells": 5, "coverage": 0.6, "lift": 3.0, "max_cards": 10}


def _dims(con) -> dict:
    out = {}
    for c in rows(con, "select c.cell, c.pack, c.country, c.angle, c.moment, c.audience, c.language,"
                       " coalesce(nullif(c.network,''), (select platform from campaigns where cell=c.cell limit 1)) network from cells c"):
        out[c["cell"]] = {"package": c["pack"] or "", "country": c["country"] or "", "network": c["network"] or "",
                          "angle": c["angle"] or "", "moment": c["moment"] or "", "audience": c["audience"] or "",
                          "language": c["language"] or ""}
    return out


def _dollars(f: dict, budgets: dict) -> float:
    d = json.loads(f.get("data") or "{}")
    for k in ("dollars", "at_risk", "spend", "wasted", "exposure"):
        v = d.get(k)
        if isinstance(v, (int, float)):
            return float(v)
    return float(budgets.get(f.get("campaign_id")) or 0.0)


def build(con, opts: dict | None = None) -> dict:
    """Recompute the open decision groups from open findings. Returns {cards, overflow, unclustered, findings}."""
    o = {**DEFAULTS, **(opts or {})}
    dims = _dims(con)
    budgets = {r["id"]: r["daily_budget"] for r in rows(con, "select id, daily_budget from campaigns")}
    props: dict = {}
    for p in rows(con, "select * from proposals where status='staged' and finding_key!=''"):
        props.setdefault(p["finding_key"], []).append(p)
    fs = rows(con, "select * from findings where status='open'")
    items = []
    for f in fs:
        ps = props.get(f["key"], [])
        items.append({"key": f["key"], "check": f["check_id"], "severity": f["severity"], "cell": f["cell"] or "",
                      "action": ps[0]["action"] if ps else "review", "dollars": _dollars(f, budgets), "title": f["title"],
                      "dims": dims.get(f["cell"] or "", {}), "proposals": [p["id"] for p in ps]})
    n_cells = max(len(dims), 1)
    level_cells: dict = {}
    for cell, d in dims.items():
        for a in DIMS:
            level_cells.setdefault(((a, d[a]),), set()).add(cell)
        for a, b in itertools.combinations(DIMS, 2):
            level_cells.setdefault(((a, d[a]), (b, d[b])), set()).add(cell)

    cards, unclustered = [], []
    rest = []
    for it in items:
        if it["check"] in CAP_CRITICAL and it["severity"] == "critical":
            cards.append(_card(it["check"], it["action"], it["severity"], "cap", it["title"], [it]))
        else:
            rest.append(it)
    buckets: dict = {}
    for it in rest:
        buckets.setdefault((it["check"], it["action"], it["severity"]), []).append(it)
    for (chk, act, sev), its in buckets.items():
        bucket_cells = {i["cell"] for i in its if i["cell"]}
        base = len(bucket_cells) / n_cells
        left = list(its)
        while True:
            left_cells = {i["cell"] for i in left if i["cell"]}
            best, best_d = None, 0.0
            for sl, cells in level_cells.items():
                if any(v == "" for _, v in sl):
                    continue
                inside = left_cells & cells
                if len(inside) < o["min_cells"]:
                    continue
                cov = len(inside) / len(cells)
                lift = cov / base if base else 0
                if cov < o["coverage"] or lift < o["lift"]:
                    continue
                d = sum(i["dollars"] for i in left if i["cell"] in inside)
                # prefer more dollars, then the simpler (one-dimension) slice
                if d > best_d + 1e-9 or (best is not None and abs(d - best_d) <= 1e-9 and len(sl) < len(best)):
                    best, best_d = sl, d
            if not best:
                break
            members = [i for i in left if i["cell"] in level_cells[best]]
            scope = " & ".join(f"{a}={v}" for a, v in best)
            cards.append(_card(chk, act, sev, scope, f"{chk}: {act} for {len(members)} cells where {scope}", members))
            left = [i for i in left if i["cell"] not in level_cells[best]]
        if len({i['cell'] for i in left}) >= o["min_cells"]:
            cards.append(_card(chk, act, sev, "portfolio", f"{chk}: {act} for {len(left)} findings across the portfolio", left))
        else:
            unclustered.extend(left)
    sev_rank = {"critical": 0, "warning": 1, "info": 2}
    cards.sort(key=lambda c: (c["scope"] != "cap", sev_rank.get(c["severity"], 3), -c["dollars"]))
    shown, overflow = cards[:o["max_cards"]], cards[o["max_cards"]:]
    _store(con, shown + overflow)
    return {"cards": shown, "overflow": {"groups": len(overflow), "findings": sum(c["findings"] for c in overflow),
                                         "dollars": round(sum(c["dollars"] for c in overflow), 2)},
            "unclustered": [{"key": i["key"], "title": i["title"], "dollars": i["dollars"]} for i in unclustered],
            "findings": len(items)}


def group_hash(con, proposal_ids: list[int]) -> str:
    ps = rows(con, f"select id, action, params, before, after from proposals where id in ({','.join('?' * len(proposal_ids))})",
              tuple(proposal_ids)) if proposal_ids else []
    canon = sorted((p["id"], p["action"], p["params"] or "", p["before"] or "", p["after"] or "") for p in ps)
    return hashlib.sha256(json.dumps(canon).encode()).hexdigest()


def _card(chk, act, sev, scope, title, members) -> dict:
    keys = sorted(i["key"] for i in members)
    gid = "g" + hashlib.sha256(f"{chk}|{act}|{sev}|{scope}|{'|'.join(keys)}".encode()).hexdigest()[:10]
    return {"id": gid, "check": chk, "action": act, "severity": sev, "scope": scope, "title": title,
            "cells": len({i["cell"] for i in members if i["cell"]}), "findings": len(members),
            "dollars": round(sum(i["dollars"] for i in members), 2), "keys": keys,
            "proposals": sorted(p for i in members for p in i["proposals"]),
            "examples": [i["title"] for i in sorted(members, key=lambda i: -i["dollars"])[:3]]}


def _store(con, cards) -> None:
    with tx(con):
        con.execute("delete from decision_groups where status='open'")
        for c in cards:
            h = group_hash(con, c["proposals"])
            c["manifest_hash"] = h
            con.execute("insert or replace into decision_groups(id, created_at, check_id, action, severity, scope, title, cells,"
                        " findings, dollars, finding_keys, examples, manifest_hash, status) values(?,?,?,?,?,?,?,?,?,?,?,?,?,'open')",
                        (c["id"], clock.iso(), c["check"], c["action"], c["severity"], c["scope"], c["title"], c["cells"],
                         c["findings"], c["dollars"], json.dumps({"keys": c["keys"], "proposals": c["proposals"]}),
                         json.dumps(c["examples"]), h))


def approve_group(con, gid: str, actor: str, quoted_hash: str, adapter, s: dict | None = None) -> dict:
    """Approve every change in a group. The quoted hash must match the group's changes as they are now;
    each child is re-checked by safety.approve (caps, fail-closed, verification)."""
    from . import safety
    g = one(con, "select * from decision_groups where id=?", (gid,))
    if not g or g["status"] != "open":
        return {"ok": False, "error": "no open group with that id"}
    pids = json.loads(g["finding_keys"])["proposals"]
    if quoted_hash != g["manifest_hash"] or group_hash(con, pids) != g["manifest_hash"]:
        return {"ok": False, "error": "the group changed since you read it: refresh and read it again"}
    out = {}
    for pid in pids:
        r = safety.approve(con, pid, actor, adapter, s=s)
        out[r["status"]] = out.get(r["status"], 0) + 1
    con.execute("update decision_groups set status='decided', decided_by=?, decided_at=?, result=? where id=?",
                (actor, clock.iso(), json.dumps(out), gid))
    safety.audit(con, actor, "group.approved", gid, {"hash": quoted_hash, "results": out})
    return {"ok": True, "results": out}
