"""The safety kernel. Plain code, outside any language model, that every change goes through.

Rules it enforces:
1. Hierarchical cash caps: cell per day, cell total, channel per window, window total.
   Exposure = reported spend + estimated reporting-lag spend + spend still possible today
   (Google may spend up to 2x the daily budget in a day).
2. Every change is a proposal with a before/after diff, an idempotency key and a 30-minute expiry.
3. Approval re-fetches the campaign; if it changed since the proposal, the proposal goes stale.
   Performance-based changes also need fresh data (the freshness interlock).
4. Execution claims the proposal atomically (no double execution) and, in the same write transaction,
   re-checks every cap including headroom already reserved by other approvals, then reserves its own.
   A reservation is released only when the network state is seen to include the change (or proves it absent).
5. Fail closed: a budget increase, a resume or a launch needs an active cash window and a cell with caps.
   Cuts and pauses are always allowed, even over a cap.
6. Increases and resumes are human-only; automation may only pause and cut.
7. The kill switch stops all automation. The emergency stop pauses every active campaign.
   They are separate controls: one stops the robot, the other stops the spend.
8. Every step is written to an append-only audit log whose entries are chained by SHA-256.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json

from . import clock, freshness
from .adapters.base import Adapter, NotSupported
from .config import load as load_settings
from .db import one, rows, tx

GENESIS = "0" * 64


# ----------------------------------------------------------------- audit log
def _canon(d) -> str:
    return json.dumps(d, sort_keys=True, separators=(",", ":"), default=str)


def audit(con, actor: str, action: str, subject: str = "", data: dict | None = None) -> str:
    with tx(con):
        prev = con.execute("select hash from audit_log order by seq desc limit 1").fetchone()
        prev_h = prev["hash"] if prev else GENESIS
        ts = clock.iso()
        body = _canon({"ts": ts, "actor": actor, "action": action, "subject": subject, "data": data or {}})
        h = hashlib.sha256((prev_h + body).encode()).hexdigest()
        con.execute("insert into audit_log(ts, actor, action, subject, data, prev_hash, hash) values(?,?,?,?,?,?,?)",
                    (ts, actor, action, subject, _canon(data or {}), prev_h, h))
    return h


def verify_chain(con) -> dict:
    """Recompute every hash. Returns {"ok": bool, "entries": n, "broken_at": seq | None}."""
    prev_h, n = GENESIS, 0
    for r in con.execute("select * from audit_log order by seq"):
        n += 1
        body = _canon({"ts": r["ts"], "actor": r["actor"], "action": r["action"], "subject": r["subject"],
                       "data": json.loads(r["data"])})
        if r["prev_hash"] != prev_h or hashlib.sha256((prev_h + body).encode()).hexdigest() != r["hash"]:
            return {"ok": False, "entries": n, "broken_at": r["seq"]}
        prev_h = r["hash"]
    return {"ok": True, "entries": n, "broken_at": None}


# ----------------------------------------------------------------- exposure and caps
ACTIVE = ("active", "enabled", "")          # a blank status counts as active (fail closed)
PAUSED = ("paused", "removed", "archived", "deleted", "disabled")


def is_active(status) -> bool:
    return (status or "") in ACTIVE or (status or "") not in PAUSED and (status or "") not in ("ended", "completed")


def active_window(con, date: str) -> dict | None:
    return one(con, "select * from windows where start<=? and end>=? order by start limit 1", (date, date))


def overdelivery(platform: str | None, s: dict) -> float:
    od = s["exposure-guard"]["overdelivery"]
    return float(od.get(platform or "", od["default"]))


_overdelivery = overdelivery   # v0.1 name


def today_state(con, s: dict) -> list[dict]:
    """Per campaign: status, daily budget and spend so far today (latest snapshot, else today's daily row).
    One query for all campaigns (no per-campaign round trips)."""
    d0 = clock.today(s["general"]["timezone"])
    q = """select c.*, sn.spend s_sp, sn.clicks s_ck, sn.impressions s_im, d.spend d_sp, d.clicks d_ck, d.impressions d_im
           from campaigns c
           left join (select campaign_id, spend, clicks, impressions,
                             row_number() over (partition by campaign_id order by ts desc) rn
                      from snapshots where date=?) sn on sn.campaign_id=c.id and sn.rn=1
           left join daily_metrics d on d.campaign_id=c.id and d.date=?"""
    out = []
    for r in rows(con, q, (d0, d0)):
        snap = r["s_sp"] is not None
        out.append({k: v for k, v in r.items() if k[:2] not in ("s_", "d_")} | {
            "spent_today": (r["s_sp"] if snap else r["d_sp"]) or 0.0,
            "clicks_today": (r["s_ck"] if snap else r["d_ck"]) or 0,
            "impressions_today": (r["s_im"] if snap else r["d_im"]) or 0})
    return out


def level_keys(c: dict, win: dict | None) -> list[str]:
    """Every cap level a campaign's spend counts against."""
    keys = []
    if c.get("cell"):
        keys += [f"cell-day:{c['cell']}", f"cell-total:{c['cell']}"]
    if win:
        keys += [f"channel:{win['window']}:{c.get('platform')}", f"window:{win['window']}"]
    return keys


def exposure(con, s: dict | None = None) -> dict:
    """Cash at risk per level. Each entry: {spent, lag, possible_today, reserved, exposure, cap, share}.

    `campaigns` gives each campaign's own share (spent, lag, possible, od) so a guard can cut siblings fairly.
    `reserved` is headroom held by approved increases that the network has not yet confirmed.
    """
    s = s or load_settings(con)
    tz = s["general"]["timezone"]
    d0 = clock.today(tz)
    frac = clock.day_fraction(tz)
    lag_h = s["exposure-guard"]["lag_hours"]
    camps = today_state(con, s)
    cells = {c["cell"]: c for c in rows(con, "select cell, daily_cap, total_cap from cells")}
    win = active_window(con, d0)

    per: dict[str, dict] = {}
    for c in camps:
        od = overdelivery(c["platform"], s)
        if not is_active(c["status"]):
            # a pause stops new spend, not spend the network has made but not reported yet
            b = c["daily_budget"] or 0.0
            rate = c["spent_today"] / max(frac * 24, 1.0)
            lag = min(rate * lag_h, max(od * b - c["spent_today"], 0.0)) if c["spent_today"] else 0.0
            poss = 0.0
        else:
            b = c["daily_budget"] or 0.0
            rate = c["spent_today"] / max(frac * 24, 1.0)          # $/hour so far today
            possible = max(od * b - c["spent_today"], 0.0)
            lag = min(rate * lag_h, possible)
            poss = possible - lag
        per[c["id"]] = {"spent": c["spent_today"], "lag": lag, "possible": poss, "od": od, "cell": c["cell"],
                        "platform": c["platform"], "daily_budget": c["daily_budget"], "status": c["status"],
                        "name": c["name"], "unknown_budget": is_active(c["status"]) and c["daily_budget"] is None}

    levels: dict[str, dict] = {}

    def bump(key, cap, spent=0.0, lag=0.0, poss=0.0, reserved=0.0):
        e = levels.setdefault(key, {"spent": 0.0, "lag": 0.0, "possible_today": 0.0, "reserved": 0.0, "cap": cap,
                                    "unknown_budgets": 0})
        e["spent"] += spent
        e["lag"] += lag
        e["possible_today"] += poss
        e["reserved"] += reserved
        return e

    w_spent: dict = {}
    caps: dict = {}
    if win:
        for r in rows(con, "select campaign_id, sum(spend) s from daily_metrics where date between ? and ? and date<? group by campaign_id",
                      (win["start"], win["end"], d0)):
            w_spent[r["campaign_id"]] = r["s"] or 0.0
        caps = {r["channel"]: r["cash_cap"] for r in rows(con, "select * from channel_caps where window=?", (win["window"],))}
    totals = {r["cell"]: r["s"] or 0.0 for r in rows(con, "select cell, sum(spend) s from daily_metrics where date<? and cell is not null"
                                                            " group by cell", (d0,))}

    def keys_for(cid, x):
        out = []
        cell = cells.get(x["cell"]) or {}
        if cell.get("daily_cap"):
            out.append((f"cell-day:{x['cell']}", cell["daily_cap"], 0.0))
        if cell.get("total_cap"):
            out.append((f"cell-total:{x['cell']}", cell["total_cap"], 0.0))
        if win:
            before = w_spent.get(cid, 0.0)
            if x["platform"] in caps:
                out.append((f"channel:{win['window']}:{x['platform']}", caps[x["platform"]], before))
            out.append((f"window:{win['window']}", win["cash_cap"], before))
        return out

    for cid, x in per.items():
        for key, cap, before in keys_for(cid, x):
            if key.startswith("cell-total:") and key not in levels:
                bump(key, cap, spent=totals.get(x["cell"], 0.0))
            e = bump(key, cap, before + x["spent"], x["lag"], x["possible"])
            e["unknown_budgets"] += 1 if x["unknown_budget"] else 0
    for r in rows(con, "select r.amount, r.campaign_id from budget_reservations r where r.status='held'"):
        x = per.get(r["campaign_id"])
        if x:
            for key, cap, _ in keys_for(r["campaign_id"], x):
                bump(key, cap, reserved=r["amount"] or 0.0)
    for e in levels.values():
        e["exposure"] = round(e["spent"] + e["lag"] + e["possible_today"] + e["reserved"], 2)
        e["share"] = round(e["exposure"] / e["cap"], 4) if e["cap"] else None
        for k in ("spent", "lag", "possible_today", "reserved"):
            e[k] = round(e[k], 2)
    return {"date": d0, "window": win["window"] if win else None, "since": win["start"] if win else None,
            "levels": levels, "campaigns": per}


def is_increase(action: str, params: dict, before: dict) -> bool:
    if action == "resume":
        return True
    if action == "set_budget":
        return float(params.get("daily_budget") or 0) > float(before.get("daily_budget") or 0) + 1e-9
    return False


def increase_delta(con, campaign_id: str, action: str, new_daily: float | None, s: dict) -> float:
    """Extra worst-case spend today that a change would allow (0 for cuts and pauses)."""
    c = one(con, "select * from campaigns where id=?", (campaign_id,)) or {}
    cur = c.get("daily_budget") or 0.0
    od = overdelivery(c.get("platform"), s)
    if action == "resume":
        return 0.0 if is_active(c.get("status")) and c.get("status") else od * cur
    if action == "set_budget" and new_daily is not None and new_daily > cur:
        return (new_daily - cur) * od if is_active(c.get("status")) else 0.0
    return 0.0


def budget_violations(con, campaign_id: str, new_daily: float | None, s: dict | None = None, action: str = "set_budget") -> list[str]:
    """Would this change let any cap be exceeded today? Returns the broken levels ([] = allowed).

    Cuts are always allowed. Increases and resumes fail closed: no active window, an unmapped campaign,
    a cell without a daily cap or a non-daily budget block them.
    """
    s = s or load_settings(con)
    c = one(con, "select * from campaigns where id=?", (campaign_id,))
    if not c:
        return ["unknown campaign"]
    cur = c["daily_budget"] or 0.0
    if action == "set_budget":
        if new_daily is None:
            return ["no budget given"]
        if new_daily <= cur + 1e-9:
            return []                                  # a cut never needs a cap check
    elif action == "resume":
        new_daily = cur
    else:
        return []
    bad = []
    if c["budget_type"] not in (None, "daily"):
        bad.append(f"budget type {c['budget_type']!r}: Moodison only raises daily budgets")
    if (c.get("currency") or "USD") != s["general"]["currency"]:
        bad.append(f"campaign currency {c['currency']} differs from {s['general']['currency']}: raise it by hand")
    d0 = clock.today(s["general"]["timezone"])
    win = active_window(con, d0)
    sf = s["safety"]
    if sf["require_window"] and not win:
        bad.append("no active cash window covers today: add one before raising spend")
    cell = one(con, "select * from cells where cell=?", (c["cell"],)) if c["cell"] else None
    if sf["require_cell_caps"] and (not cell or not cell.get("daily_cap")):
        bad.append("campaign is not mapped to a cell with a daily cap")
    if cell and cell.get("daily_cap") and new_daily > cell["daily_cap"]:
        bad.append(f"cell-day:{c['cell']}: daily budget {new_daily:.2f} above the cell's daily cap {cell['daily_cap']:.2f}")
    delta = increase_delta(con, campaign_id, action, new_daily, s)
    if delta > 0:
        ex = exposure(con, s)["levels"]
        for key in level_keys(c, win):
            e = ex.get(key)
            if e and e["cap"] and e["exposure"] + delta > e["cap"]:
                bad.append(f"{key}: exposure would be {e['exposure'] + delta:.2f} of {e['cap']:.2f}")
    return bad


def _reserve(con, pid: int, campaign_id: str, amount: float) -> None:
    con.execute("insert or replace into budget_reservations(proposal_id, campaign_id, amount, status, created_at) values(?,?,?,?,?)",
                (pid, campaign_id, round(amount, 4), "held", clock.iso()))


def _release(con, pid: int, why: str = "released") -> None:
    con.execute("update budget_reservations set status=?, released_at=? where proposal_id=? and status='held'",
                (why, clock.iso(), pid))


# ----------------------------------------------------------------- proposals
def _state(adapter: Adapter, campaign_id: str) -> dict | None:
    st = adapter.get_campaign(campaign_id)
    return {"status": st.status, "daily_budget": st.daily_budget} if st else None


def _after(action: str, params: dict, before: dict) -> dict:
    if action == "pause":
        return {**before, "status": "paused"}
    if action == "resume":
        return {**before, "status": "active"}
    if action == "set_budget":
        return {**before, "daily_budget": round(float(params["daily_budget"]), 2)}
    return dict(before)


def propose(con, adapter: Adapter, *, action: str, campaign_id: str, reason: str, check_id: str = "manual",
            finding_key: str = "", params: dict | None = None, kind: str = "performance", platform: str = "",
            target: str = "", actor: str = "moodison", s: dict | None = None, group_id: str | None = None) -> dict:
    """Stage one change. Returns the proposal row, or {"blocked": reason}.

    One staged change per (campaign, action, kind, params). A safety change supersedes a staged
    performance change on the same campaign (a +20% scale must never block an exposure cut).
    """
    s = s or load_settings(con)
    params = params or {}
    pj = _canon(params)
    staged = rows(con, "select * from proposals where campaign_id=? and status='staged'", (campaign_id,))
    for o in staged:
        if o["action"] == action and o["kind"] == kind and (o["params"] or "{}") == pj:
            return o
    # v0.3: a pause is the strongest stop, so a money-loss pause is never blocked by a staged safety budget cut
    # (found by the adversary refund-fraud scenario): the pause supersedes the cut instead.
    if kind == "performance" and action != "pause" and any(o["kind"] == "safety" for o in staged):
        return {"blocked": "a safety change is already staged for this campaign"}
    if kind == "safety" or action == "pause":
        for o in staged:
            if o["kind"] == "performance" or (action == "pause" and o["action"] == "set_budget"):
                con.execute("update proposals set status='superseded', result=? where id=? and status='staged'",
                            ("superseded by a pause" if action == "pause" else "superseded by a safety change", o["id"]))
                audit(con, actor, "proposal.superseded", str(o["id"]), {"by_check": check_id})
    try:
        before = _state(adapter, campaign_id)
    except Exception as e:  # noqa: BLE001
        before = None
        reason += f" (state read failed: {type(e).__name__})"
    if before is None:
        c = one(con, "select status, daily_budget from campaigns where id=?", (campaign_id,))
        before = {"status": c["status"], "daily_budget": c["daily_budget"]} if c else {"status": "unknown", "daily_budget": None}
    if kind == "performance" and action == "set_budget":
        from .factory import in_learning
        if in_learning(con, campaign_id):
            return {"blocked": "campaign is in its learning phase: budget edits would reset it (safety cuts still run)"}
    if action == "pause" and before.get("status") == "paused":
        return {"blocked": "already paused"}
    if action in ("set_budget", "resume"):
        bad = budget_violations(con, campaign_id, float(params["daily_budget"]) if action == "set_budget" else None, s, action)
        if bad:
            audit(con, actor, "proposal.blocked", campaign_id, {"action": action, "params": params, "violations": bad})
            return {"blocked": "; ".join(bad)}
    after = _after(action, params, before)
    t = clock.now()
    idem = hashlib.sha256(_canon([action, campaign_id, params, finding_key, kind, clock.iso(t)]).encode()).hexdigest()[:32]
    exp = clock.iso(t + dt.timedelta(minutes=s["proposals"]["expiry_minutes"]))
    with tx(con):
        con.execute("insert into proposals(idem_key, finding_key, check_id, action, platform, campaign_id, target, params,"
                    " before, after, reason, kind, status, created_at, expires_at, group_id)"
                    " values(?,?,?,?,?,?,?,?,?,?,?,?, 'staged', ?, ?, ?)",
                    (idem, finding_key, check_id, action, platform, campaign_id, target, pj, _canon(before),
                     _canon(after), reason, kind, clock.iso(t), exp, group_id))
        pid = con.execute("select last_insert_rowid()").fetchone()[0]
    audit(con, actor, "proposal.staged", str(pid), {"action": action, "campaign_id": campaign_id, "before": before,
                                                    "after": after, "reason": reason, "kind": kind})
    return one(con, "select * from proposals where id=?", (pid,))


def expire(con) -> int:
    n = 0
    for p in rows(con, "select id, expires_at from proposals where status='staged'"):
        if p["expires_at"] and clock.parse(p["expires_at"]) < clock.now():
            con.execute("update proposals set status='expired' where id=? and status='staged'", (p["id"],))
            audit(con, "moodison", "proposal.expired", str(p["id"]))
            n += 1
    return n


def _finish(con, pid, status, actor, result, auto=False):
    con.execute("update proposals set status=?, decided_by=?, decided_at=?, result=?, auto=? where id=?",
                (status, actor, clock.iso(), result, 1 if auto else 0, pid))
    audit(con, actor, f"proposal.{status}", str(pid), {"result": result, "auto": auto})
    return {"id": pid, "status": status, "result": result}


def automation_allowed(s: dict, check_id: str, increase: bool = False) -> tuple[bool, str]:
    from .config import AUTO_CHECKS
    a = s["automation"]
    if a["kill_switch"]:
        return False, "kill switch engaged"
    if increase:
        return False, "budget increases and resumes need a person"
    if check_id not in AUTO_CHECKS:
        return False, f"{check_id} never runs on its own"
    if check_id == "exposure-guard" and a["exposure_override"]:
        return True, "exposure override"
    if not a["enabled"]:
        return False, "automation is off"
    if not a["per_check"].get(check_id):
        return False, f"automation is off for {check_id}"
    return True, "automation on"


def approve(con, pid: int, actor: str, adapter: Adapter, auto: bool = False, s: dict | None = None) -> dict:
    """Approve and execute one proposal, with every safety step. Returns {id, status, result}."""
    s = s or load_settings(con)
    p = one(con, "select * from proposals where id=?", (pid,))
    if not p:
        return {"id": pid, "status": "missing", "result": "no such proposal"}
    if p["status"] != "staged":
        return {"id": pid, "status": p["status"], "result": "not staged"}
    if clock.parse(p["expires_at"]) < clock.now():
        return _finish(con, pid, "expired", actor, "expired before approval: stage it again with fresh data")
    params = json.loads(p["params"] or "{}")
    before = json.loads(p["before"])
    increase = is_increase(p["action"], params, before)
    if auto:
        live = load_settings(con)     # switches are re-read right before any automated change
        ok, why = automation_allowed(live, p["check_id"], increase)
        if not ok:
            return {"id": pid, "status": "staged", "result": why}
    if p["kind"] == "performance":
        ok, stale = freshness.fresh(con, s, freshness.PERFORMANCE_FEEDS)
        if not ok:
            audit(con, actor, "proposal.refused", str(pid), {"why": "stale data", "feeds": stale})
            return {"id": pid, "status": "staged", "result": f"refused: stale data ({', '.join(stale)})"}
    try:
        now_state = _state(adapter, p["campaign_id"])
    except Exception as e:  # noqa: BLE001
        return {"id": pid, "status": "staged", "result": f"refused: cannot re-read the campaign ({type(e).__name__})"}
    if now_state is None:
        return _finish(con, pid, "stale", actor, "campaign not found on re-read")
    changed = [k for k in ("status", "daily_budget") if now_state.get(k) != before.get(k)]
    if changed:
        return _finish(con, pid, "stale", actor, f"campaign changed since the proposal ({', '.join(changed)}): review again")
    if p["kind"] == "performance" and p["action"] == "pause":
        cell = one(con, "select cell from campaigns where id=?", (p["campaign_id"],))
        if cell and cell["cell"]:
            new_sales = one(con, "select count(*) n from order_events where event_type='purchase' and cell=? and received_at>?",
                            (cell["cell"], p["created_at"]))["n"]
            if new_sales:
                return _finish(con, pid, "stale", actor, f"{new_sales} new sale(s) in the cell since the proposal: review again")
    # Validate caps, claim the proposal and reserve headroom in ONE write transaction, so two approvals
    # can never spend the same headroom. The network call happens after the commit.
    new_daily = float(params["daily_budget"]) if p["action"] == "set_budget" else None
    with tx(con):
        cur = one(con, "select status from proposals where id=?", (pid,))
        if not cur or cur["status"] != "staged":
            return {"id": pid, "status": "busy", "result": "another approval is running"}
        if p["action"] in ("set_budget", "resume"):
            bad = budget_violations(con, p["campaign_id"], new_daily, s, p["action"])
            if bad:
                return _finish(con, pid, "blocked", actor, "; ".join(bad))
        delta = increase_delta(con, p["campaign_id"], p["action"], new_daily, s) if increase else 0.0
        con.execute("update proposals set status='executing', decided_by=?, decided_at=? where id=? and status='staged'",
                    (actor, clock.iso(), pid))
        if delta > 0:
            _reserve(con, pid, p["campaign_id"], delta)
        audit(con, actor, "proposal.approved", str(pid), {"auto": auto, "reserved": round(delta, 2)})
    try:
        if p["action"] == "pause":
            res = adapter.pause(p["campaign_id"], p["idem_key"])
        elif p["action"] == "resume":
            res = adapter.resume(p["campaign_id"], p["idem_key"])
        elif p["action"] == "set_budget":
            res = adapter.set_budget(p["campaign_id"], float(params["daily_budget"]), p["idem_key"])
        else:
            return _finish(con, pid, "approved", actor, f"no executor for {p['action']}: apply by hand", auto)
    except NotSupported as e:
        # a person applies it; the reservation stays until a sync shows the change (or 24 hours pass)
        _executed(con, p, increase, s)
        return _finish(con, pid, "approved", actor, f"manual: {e}", auto)
    except Exception as e:  # noqa: BLE001
        # The request may or may not have landed (timeouts). Never assume: the reconciler re-reads.
        return _finish(con, pid, "unknown", actor, f"{type(e).__name__}: {str(e)[:200]}. Outcome unknown: Moodison will "
                                                    "re-read the campaign before anything else is tried.", auto)
    finally:
        getattr(adapter, "invalidate", lambda: None)()
    expected = {k: v for k, v in json.loads(p["after"]).items() if k in ("status", "daily_budget") and v is not None}
    try:
        ok = adapter.verify(p["campaign_id"], expected)
    except Exception:  # noqa: BLE001
        ok = False
    if ok:
        with tx(con):
            con.execute("update campaigns set status=coalesce(?, status), daily_budget=coalesce(?, daily_budget) where id=?",
                        (expected.get("status"), expected.get("daily_budget"), p["campaign_id"]))
            _release(con, pid)
        _executed(con, p, increase, s)
    return _finish(con, pid, "applied" if ok else "unverified", actor,
                   res.message + ("; verified" if ok else "; not verified on re-read: check the network"), auto)


KILL_CHECKS = ("bayes-kill",)


def _executed(con, p: dict, increase: bool, s: dict) -> None:
    """Bookkeeping after a change was carried out: charge the decision to the FDR error budget (v0.3: only
    executed decisions count) and open a loss contract for an allocator increase. Never blocks the change."""
    try:
        from . import contracts, portfolio
        c = one(con, "select cell from campaigns where id=?", (p["campaign_id"],)) or {}
        cell = c.get("cell")
        if not cell:
            return
        if p["check_id"] in KILL_CHECKS and (p["action"] == "pause" or (p["action"] == "set_budget" and not increase)):
            portfolio.mark_executed(con, cell, ("kill", "money_stop"), p["id"])
        elif p["check_id"] == "allocator" and increase and p["action"] == "set_budget":
            portfolio.mark_executed(con, cell, ("scale",), p["id"])
            contracts.open_contract(con, p, s)
    except Exception:  # noqa: BLE001 - bookkeeping only
        pass


def reconcile(con, adapter: Adapter, s: dict | None = None) -> dict:
    """Settle changes whose outcome is not known yet (timeouts, crashes, unverified, manual increases).

    Re-reads each campaign: if it shows the change, the proposal is applied; if it still shows the old
    state, the change did not land (failed, safe to stage again). Reservations follow the outcome.
    """
    s = s or load_settings(con)
    wait = dt.timedelta(minutes=s["safety"]["reconcile_after_minutes"])
    out = {"applied": 0, "failed": 0, "released": 0, "pending": 0}
    for p in rows(con, "select * from proposals where status in ('executing','unknown','unverified') or "
                       "(status='approved' and id in (select proposal_id from budget_reservations where status='held'))"):
        if p["decided_at"] and clock.now() - clock.parse(p["decided_at"]) < wait:
            out["pending"] += 1
            continue
        try:
            st = _state(adapter, p["campaign_id"])
        except Exception:  # noqa: BLE001
            out["pending"] += 1
            continue
        after = {k: v for k, v in json.loads(p["after"]).items() if k in ("status", "daily_budget") and v is not None}
        before = json.loads(p["before"])
        if st and all((abs((st.get(k) or 0) - v) <= 0.01) if isinstance(v, float) else st.get(k) == v for k, v in after.items()):
            with tx(con):
                con.execute("update campaigns set status=coalesce(?, status), daily_budget=coalesce(?, daily_budget) where id=?",
                            (after.get("status"), after.get("daily_budget"), p["campaign_id"]))
                _release(con, p["id"])
                if p["status"] != "approved":
                    _finish(con, p["id"], "applied", "reconciler", (p["result"] or "") + " | reconciled: the network shows the change")
            out["applied" if p["status"] != "approved" else "released"] += 1
        elif p["status"] == "approved":
            if clock.now() - clock.parse(p["decided_at"]) > dt.timedelta(hours=24):
                _release(con, p["id"], "expired")
                out["released"] += 1
        elif st and all(st.get(k) == before.get(k) for k in ("status", "daily_budget")):
            with tx(con):
                _release(con, p["id"], "not landed")
                _finish(con, p["id"], "failed", "reconciler", (p["result"] or "") + " | reconciled: the change did not land; stage it again")
            out["failed"] += 1
        else:
            out["pending"] += 1
    return out


def reject(con, pid: int, actor: str, note: str = "") -> dict:
    p = one(con, "select status from proposals where id=?", (pid,))
    if not p or p["status"] != "staged":
        return {"id": pid, "status": p["status"] if p else "missing", "result": "not staged"}
    return _finish(con, pid, "rejected", actor, note or "rejected")


# ----------------------------------------------------------------- switches
def set_kill_switch(con, on: bool, actor: str) -> dict:
    from .config import save
    save(con, {"automation": {"kill_switch": bool(on)}})
    audit(con, actor, "kill_switch.on" if on else "kill_switch.off")
    return {"kill_switch": bool(on)}


def emergency_stop(con, adapter: Adapter, actor: str, confirm: bool = False) -> dict:
    """Pause every campaign that is not already paused (a human action), and engage the kill switch.

    Reads a fresh campaign list from the network (the local copy may be stale), pauses everything not
    paused (a blank status counts as active), then verifies with one bulk read instead of one per campaign.
    """
    if not confirm:
        return {"error": "emergency stop needs confirm=true"}
    set_kill_switch(con, True, actor)
    audit(con, actor, "emergency_stop.start")
    s = load_settings(con)
    d0 = clock.today(s["general"]["timezone"])
    try:
        live = {c.id: {"id": c.id, "name": c.name, "status": c.status} for c in adapter.read_campaigns(d0, d0)}
    except Exception:  # noqa: BLE001 - fall back to the local copy
        live = {}
    for c in rows(con, "select id, name, status from campaigns"):
        live.setdefault(c["id"], c)
    targets = [c for c in live.values() if (c["status"] or "") not in PAUSED]
    results, sent = [], []
    for c in targets:
        key = hashlib.sha256(f"emergency|{c['id']}|{clock.iso()}".encode()).hexdigest()[:32]
        try:
            r = adapter.pause(c["id"], key)
            sent.append(c)
            results.append({"campaign": c["name"], "id": c["id"], "ok": False, "result": r.message})
        except Exception as e:  # noqa: BLE001
            results.append({"campaign": c["name"], "id": c["id"], "ok": False, "result": f"{type(e).__name__}: {e}. Pause it by hand."})
    getattr(adapter, "invalidate", lambda: None)()
    try:
        after = {c.id: c.status for c in adapter.read_campaigns(d0, d0)}
    except Exception:  # noqa: BLE001
        after = {}
    for r in results:
        if after.get(r["id"]) == "paused":
            r["ok"] = True
            con.execute("update campaigns set status='paused' where id=?", (r["id"],))
        elif r["result"] and "by hand" not in r["result"]:
            r["result"] += "; not verified on re-read: check the network"
    audit(con, actor, "emergency_stop.done", "", {"results": results})
    return {"paused": sum(r["ok"] for r in results), "failed": [r for r in results if not r["ok"]], "results": results}
