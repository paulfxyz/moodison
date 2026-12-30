"""One sweep: sync, run every check, keep the finding lifecycle, stage proposals, apply allowed ones.

Finding lifecycle:
- new reading -> `pending`; it opens after `confirm_hits` readings in a row (hysteresis),
  except critical findings of financial checks, which open on the first reading.
- an open finding that is not seen for `clear_misses` sweeps resolves.
- a check that is UNKNOWN (stale feed) neither opens nor resolves anything.
"""
from __future__ import annotations

import json

from . import adapters, clock, ledger, safety
from .checks import REGISTRY, Ctx, Finding
from .config import load as load_settings
from .db import one, rows, tx
from .freshness import fresh


def run_checks(con, s: dict) -> tuple[list[Finding], dict]:
    ctx = Ctx(con, s)
    found, status = [], {}
    for cid, chk in REGISTRY.items():
        ok, stale = fresh(con, s, chk.feeds) if chk.feeds else (True, [])
        if not ok:
            status[cid] = ("unknown", "stale or missing feed: " + ", ".join(stale))
            continue
        try:
            fs = chk.fn(ctx)
            found += fs
            status[cid] = ("ok", f"{len(fs)} finding(s)")
        except Exception as e:  # noqa: BLE001 - one broken check must not stop the others
            status[cid] = ("error", f"{type(e).__name__}: {e}")
    try:
        from . import portfolio
        portfolio.record(con, ctx)
    except Exception:  # noqa: BLE001 - bookkeeping only
        pass
    try:
        from . import negatives
        negatives.store(con, ctx._cache.get("negative_mining") or [])
    except Exception:  # noqa: BLE001 - bookkeeping only
        pass
    return found, status


def sweep(con, adapter=None, source: str = "manual") -> dict:
    s = load_settings(con)
    adapter = adapter or adapters.get(con, s)
    err, synced = None, 0
    safety.expire(con)
    try:
        synced = adapters.sync(con, adapter, s)
    except Exception as e:  # noqa: BLE001
        err = f"sync failed: {type(e).__name__}: {str(e)[:200]}"
    try:
        safety.reconcile(con, adapter, s)          # settle changes whose outcome is unknown before anything new
    except Exception as e:  # noqa: BLE001
        err = (err + "; " if err else "") + f"reconcile failed: {type(e).__name__}"
    try:
        ledger.sync_holds(con)                     # a bad order row must never stop the money checks
    except Exception as e:  # noqa: BLE001
        err = (err + "; " if err else "") + f"commission holds failed: {type(e).__name__}: {str(e)[:120]}"
    moments_done = {}
    try:
        from . import moments
        moments_done = moments.run(con, s)      # retire cells of ended moments, draft batches for upcoming ones
    except Exception as e:  # noqa: BLE001
        err = (err + "; " if err else "") + f"moments failed: {type(e).__name__}: {str(e)[:120]}"
    found, status = run_checks(con, s)
    t = clock.iso()
    for cid, (st, why) in status.items():
        con.execute("insert or replace into check_status values(?,?,?,?)", (cid, st, why, t))
    unknown = {c for c, (st, _) in status.items() if st != "ok"}
    H = s["hysteresis"]
    seen, opened, to_propose = set(), 0, []
    with tx(con):
        for f in found:
            if f.key in seen:
                continue
            seen.add(f.key)
            chk = REGISTRY[f.check_id]
            bypass = chk.financial and f.severity == "critical"
            r = one(con, "select * from findings where key=?", (f.key,))
            data = json.dumps(f.data, default=str)
            if r and r["status"] == "dismissed":
                # a dismissal is a snooze: it ends after `dismiss_hours`, or at once if the severity escalates
                rank = {"info": 0, "warning": 1, "critical": 2}
                until = r.get("dismissed_until")
                escalated = rank.get(f.severity, 0) > rank.get(r.get("dismissed_severity") or r["severity"], 0)
                if not escalated and (not until or clock.parse(until) > clock.now()):
                    continue
                con.execute("update findings set status='pending', hits=0, dismissed_until=null where id=?", (r["id"],))
                r = {**r, "status": "pending", "hits": 0}
            if r and r["status"] in ("open", "pending"):
                hits = r["hits"] + 1
                st = "open" if r["status"] == "open" or bypass or hits >= H["confirm_hits"] else "pending"
                con.execute("update findings set severity=?, title=?, detail=?, data=?, last_seen=?, hits=?, misses=0, status=?,"
                            " opened_at=coalesce(opened_at, case when ?='open' then ? end) where id=?",
                            (f.severity, f.title, f.detail, data, t, hits, st, st, t, r["id"]))
                if st == "open" and r["status"] == "pending":
                    opened += 1
            else:
                st = "open" if bypass or H["confirm_hits"] <= 1 else "pending"
                # upsert keeps the row id and any label a person gave it
                con.execute("insert into findings(key, check_id, severity, platform, target, campaign_id, cell, title, detail, data,"
                            " status, opened_at, first_seen, last_seen, hits, misses) values(?,?,?,?,?,?,?,?,?,?,?,?,?,?,1,0)"
                            " on conflict(key) do update set check_id=excluded.check_id, severity=excluded.severity,"
                            " platform=excluded.platform, target=excluded.target, campaign_id=excluded.campaign_id, cell=excluded.cell,"
                            " title=excluded.title, detail=excluded.detail, data=excluded.data, status=excluded.status,"
                            " opened_at=excluded.opened_at, first_seen=excluded.first_seen, last_seen=excluded.last_seen,"
                            " hits=1, misses=0, resolved_at=null",
                            (f.key, f.check_id, f.severity, f.platform, f.target, f.campaign_id, f.cell, f.title, f.detail, data,
                             st, t if st == "open" else None, t, t))
                opened += st == "open"
            if st == "open" and f.propose:
                to_propose.append(f)
        resolved = 0
        for r in rows(con, "select id, key, check_id, misses, status from findings where status in ('open','pending')"):
            if r["key"] in seen or r["check_id"] in unknown:
                continue
            if r["status"] == "pending":
                con.execute("update findings set status='dropped', resolved_at=? where id=?", (t, r["id"]))
            elif r["misses"] + 1 >= H["clear_misses"]:
                con.execute("update findings set status='resolved', resolved_at=?, misses=misses+1 where id=?", (t, r["id"]))
                resolved += 1
            else:
                con.execute("update findings set misses=misses+1 where id=?", (r["id"],))
    staged, applied = 0, 0
    live = load_settings(con)          # the kill switch is re-read just before any automated change
    for f in to_propose:
        items = [(cid, {"action": f.propose["action"], **({"daily_budget": f.propose["params"]["daily_budget"]}
                                                          if f.propose.get("params") else {})})
                 for cid in f.propose.get("campaign_ids") or []]
        items += sorted((f.propose.get("per_campaign") or {}).items())
        for cid, it in items:
            c = one(con, "select * from campaigns where id=?", (cid,)) or {}
            params = {"daily_budget": it["daily_budget"]} if it["action"] == "set_budget" else None
            p = safety.propose(con, adapter, action=it["action"], campaign_id=cid, reason=f.title, check_id=f.check_id,
                               finding_key=f.key, params=params, kind=f.propose.get("kind", "performance"),
                               platform=c.get("platform", ""), target=c.get("name", cid), s=s)
            if "blocked" in p or p.get("status") != "staged":
                continue
            staged += 1
            inc = safety.is_increase(p["action"], params or {}, json.loads(p["before"]))
            ok, _ = safety.automation_allowed(live, f.check_id, inc)
            if ok:
                res = safety.approve(con, p["id"], "auto", adapter, auto=True, s=s)
                applied += res["status"] == "applied"
    con.execute("insert into runs(ts, source, rows, findings, opened, resolved, unknown, error) values(?,?,?,?,?,?,?,?)",
                (t, source, synced, len(seen), opened, resolved, len(unknown), err))
    return {"findings": len(seen), "opened": opened, "resolved": resolved, "unknown": sorted(unknown),
            "staged": staged, "applied": applied, "moments": moments_done, "error": err}
