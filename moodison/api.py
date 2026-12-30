"""FastAPI app: JSON API, the signed order webhook, the MCP endpoint and the dashboard.

Auth: MOODISON_API_TOKENS="name:role:token,..." with roles viewer < operator < approver < admin.
The legacy MOODISON_API_TOKEN is one admin token named "admin". With no token at all the API is
open to the local machine only (`moodison serve` refuses a public host without a token) and the
actor is "local". The actor always comes from the token, never from a request header.
The webhook uses its own HMAC signature (MOODISON_WEBHOOK_SECRET).
"""
from __future__ import annotations

import hmac
import os
from pathlib import Path

import json

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, adapters, allocator, brief, clock, freshness, ledger, memory, replay, safety, stats
from .adapters import csv as csv_adapter
from .adapters import webhook
from .checks import REGISTRY
from .config import DEFAULTS
from .config import load as load_settings
from .config import save as save_settings
from .db import connect, db_path, one, rows
from .decisions import cell_decisions

STATIC = Path(__file__).parent / "static"


def get_con():
    con = connect(os.environ.get("MOODISON_DB") or db_path())
    try:
        yield con
    finally:
        con.close()


ROLES = {"viewer": 0, "operator": 1, "approver": 2, "admin": 3}


def tokens() -> list[tuple[str, str, str]]:
    """[(name, role, token)] from the environment. Malformed entries are ignored."""
    out = []
    for part in (os.environ.get("MOODISON_API_TOKENS") or "").split(","):
        bits = part.strip().split(":", 2)
        if len(bits) == 3 and bits[1] in ROLES and len(bits[2]) >= 16:
            out.append((bits[0][:40], bits[1], bits[2]))
    if os.environ.get("MOODISON_API_TOKEN"):
        out.append(("admin", "admin", os.environ["MOODISON_API_TOKEN"]))
    return out


def principal(authorization: str | None) -> tuple[str, str]:
    """(actor, role) for a request. Raises 401 on a missing or wrong token when tokens are configured."""
    toks = tokens()
    if not toks:
        return "local", "admin"
    given = (authorization or "").removeprefix("Bearer ").strip()
    for name, role, tok in toks:
        if given and hmac.compare_digest(given.encode(), tok.encode()):
            return name, role
    raise HTTPException(401, "missing or wrong API token")


def need(role: str):
    def dep(authorization: str | None = Header(default=None)) -> str:
        actor, r = principal(authorization)
        if ROLES[r] < ROLES[role]:
            raise HTTPException(403, f"{actor} is a {r}; this needs {role}")
        return actor
    return dep


def auth(authorization: str | None = Header(default=None)):
    principal(authorization)


def actor_of(authorization: str | None = Header(default=None)) -> str:
    return principal(authorization)[0]


OPERATOR, APPROVER = Depends(need("operator")), Depends(need("approver"))


app = FastAPI(title="Moodison", version=__version__)
app.mount("/static", StaticFiles(directory=STATIC), name="static")
A = [Depends(auth)]


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "version": __version__}


@app.get("/api/overview", dependencies=A)
def overview(con=Depends(get_con)):
    s = load_settings(con)
    counts = {r["severity"]: r["n"] for r in rows(con, "select severity, count(*) n from findings where status='open' group by severity")}
    return {"version": __version__, "date": clock.today(s["general"]["timezone"]), "counts": counts,
            "staged": one(con, "select count(*) n from proposals where status='staged'")["n"],
            "automation": s["automation"], "adapter": s["general"]["adapter"], "freshness": freshness.status(con, s),
            "exposure": safety.exposure(con, s), "runs": rows(con, "select * from runs order by id desc limit 5"),
            "summary": {k: v for k, v in ledger.summary(con).items() if k not in ("cells", "channels")}}


@app.get("/api/findings", dependencies=A)
def findings(status: str = "open", con=Depends(get_con)):
    q = "select * from findings where status=?" if status != "all" else "select * from findings where ?=?"
    a = (status,) if status != "all" else (1, 1)
    out = rows(con, q + " order by case severity when 'critical' then 0 when 'warning' then 1 else 2 end, last_seen desc limit 300", a)
    st = {r["check_id"]: r for r in rows(con, "select * from check_status")}
    return {"findings": out, "checks": [{"id": c.id, "label": c.label, "feeds": c.feeds, "financial": c.financial, "action": c.action,
                                         "summary": c.summary, "status": (st.get(c.id) or {}).get("status"),
                                         "reason": (st.get(c.id) or {}).get("reason")} for c in REGISTRY.values()]}


@app.post("/api/findings/{fid}/dismiss", dependencies=A)
def dismiss(fid: int, con=Depends(get_con), actor: str = OPERATOR):
    """Snooze a finding for `findings.dismiss_hours`. It comes back sooner if its severity escalates.
    Cap and freshness findings cannot be dismissed (409): fix the cause instead."""
    import datetime as _dt
    s = load_settings(con)
    f = one(con, "select * from findings where id=?", (fid,))
    if not f:
        raise HTTPException(404, "no such finding")
    if f["check_id"] in s["findings"]["undismissable"]:
        raise HTTPException(409, f"{f['check_id']} findings cannot be dismissed: fix the cause")
    until = clock.iso(clock.now() + _dt.timedelta(hours=s["findings"]["dismiss_hours"]))
    con.execute("update findings set status='dismissed', resolved_at=?, dismissed_until=?, dismissed_severity=severity where id=?",
                (clock.iso(), until, fid))
    safety.audit(con, actor, "finding.dismissed", str(fid), {"until": until})
    return {"ok": True, "until": until}


@app.post("/api/findings/{fid}/label", dependencies=A)
def label(fid: int, body: dict = Body(...), con=Depends(get_con), actor: str = OPERATOR):
    lab = body.get("label")
    if lab not in ("true", "false", "unclear"):
        raise HTTPException(400, "label must be true, false or unclear")
    con.execute("update findings set label=? where id=?", (lab, fid))
    safety.audit(con, actor, "finding.labelled", str(fid), {"label": lab})
    return {"ok": True}


@app.get("/api/proposals", dependencies=A)
def proposals(con=Depends(get_con)):
    safety.expire(con)
    return {"proposals": rows(con, "select * from proposals order by case status when 'staged' then 0 else 1 end, id desc limit 200")}


@app.post("/api/proposals/{pid}/approve", dependencies=A)
def approve(pid: int, con=Depends(get_con), actor: str = APPROVER):
    s = load_settings(con)
    return safety.approve(con, pid, actor, adapters.get(con, s), s=s)


@app.post("/api/proposals/{pid}/reject", dependencies=A)
def reject(pid: int, body: dict = Body(default={}), con=Depends(get_con), actor: str = OPERATOR):
    return safety.reject(con, pid, actor, (body or {}).get("note", ""))


@app.get("/api/ledger", dependencies=A)
def ledger_summary(since: str | None = None, until: str | None = None, con=Depends(get_con)):
    return ledger.summary(con, since, until)


@app.get("/api/ledger/orders", dependencies=A)
def ledger_orders(since: str | None = None, until: str | None = None, con=Depends(get_con)):
    return {"orders": ledger.orders(con, since, until)[-300:]}


@app.post("/api/holds/{order_id}/{decision}", dependencies=A)
def hold(order_id: str, decision: str, con=Depends(get_con), actor: str = APPROVER):
    if decision not in ("release", "void"):
        raise HTTPException(400, "release or void")
    st = "released" if decision == "release" else "voided"
    con.execute("update commission_holds set status=?, decided_at=?, decided_by=? where order_id=?", (st, clock.iso(), actor, order_id))
    safety.audit(con, actor, f"commission.{st}", order_id)
    return {"ok": True}


@app.get("/api/decisions", dependencies=A)
def decisions(con=Depends(get_con)):
    s = load_settings(con)
    sp = s["stats"]
    return {"cells": cell_decisions(con, s), "kill_table": stats.kill_table(sp["kill_p"], prior_sales=sp["prior_sales"],
                                                                            prior_spend_caps=sp["prior_spend_caps"])}


@app.get("/api/allocator", dependencies=A)
def alloc(budget_left: float | None = None, con=Depends(get_con)):
    s = load_settings(con)
    if budget_left is None:
        w = safety.active_window(con, clock.today(s["general"]["timezone"]))
        spent = one(con, "select coalesce(sum(spend),0) s from daily_metrics where date between ? and ?", (w["start"], w["end"]))["s"] if w else 0
        budget_left = max((w["cash_cap"] if w else 1000) - spent, 0)
    return allocator.recommend(con, budget_left)


# ---------------------------------------------------------------- v0.2: portfolio, factory, roll-ups
@app.get("/api/portfolio", dependencies=A)
def portfolio_view(daily_budget: float | None = None, con=Depends(get_con)):
    """Pooled fit, per-cell decisions (with FDR), tomorrow's allocator plan, roll-up cards, batches and the queue."""
    from . import cellalloc, jobs, rollup
    from .checks.base import Ctx
    s = load_settings(con)
    ctx = Ctx(con, s)
    from .portfolio import analyse
    full = ctx._cache.setdefault("portfolio_full", analyse(ctx))
    if daily_budget is None:
        daily_budget = sum(c["daily_budget"] or 0 for c in ctx.campaigns if (c["status"] or "") in ("active", "enabled"))
    plan = cellalloc.plan(ctx, float(daily_budget), s)
    fit = {k: v for k, v in full["fit"].items() if k != "mu"}
    cells = [{"cell": k, **{x: v.get(x) for x in ("decision", "spend", "sales", "cap", "cpa", "prior_theta",
                                                  "posterior_theta", "kill_error", "scale_error", "reason", "kill_regret",
                                                  "trickle", "rho", "recent_cash", "dollars_to_next")}}
             for k, v in sorted(full["cells"].items())]
    groups = rollup.build(con)
    batches = rows(con, "select id, template_id, state, stage, cells, max_daily, manifest_hash, created_at, approved_by,"
                        " halted from batches order by created_at desc limit 20")
    return {"fit": fit, "cells": cells, "plan": plan, "groups": groups, "batches": batches, "jobs": jobs.queue_summary(con)}


@app.get("/api/batches/{bid}", dependencies=A)
def batch_detail(bid: str, con=Depends(get_con)):
    b = one(con, "select * from batches where id=?", (bid,))
    if not b:
        raise HTTPException(404, "no such batch")
    b["manifest"] = json.loads(b["manifest"])
    return b


@app.post("/api/factory/batches", dependencies=A)
def draft_batch(body: dict = Body(...), con=Depends(get_con), actor: str = OPERATOR):
    """Draft a batch from a template (JSON object, or {"toml": "..."}). Nothing is created until approved."""
    from . import factory
    try:
        return factory.build_batch(con, body.get("toml") or body, actor=actor, max_cells=body.get("max_cells"))
    except (ValueError, KeyError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/batches/{bid}/approve", dependencies=A)
def approve_batch(bid: str, body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    from . import factory
    return factory.approve_batch(con, bid, actor, (body or {}).get("manifest_hash", ""))


@app.post("/api/batches/{bid}/verify", dependencies=A)
def verify_batch(bid: str, con=Depends(get_con), actor: str = OPERATOR):
    from . import factory
    return factory.verify_batch(con, adapters.get(con, load_settings(con)), bid)


@app.post("/api/batches/{bid}/advance", dependencies=A)
def advance_batch(bid: str, body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    from . import factory
    s = load_settings(con)
    return factory.advance(con, adapters.get(con, s), bid, actor, (body or {}).get("manifest_hash", ""), s)


@app.post("/api/groups/{gid}/approve", dependencies=A)
def approve_group(gid: str, body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    from . import rollup
    s = load_settings(con)
    return rollup.approve_group(con, gid, actor, (body or {}).get("manifest_hash", ""), adapters.get(con, s), s)


@app.get("/api/experiments", dependencies=A)
def experiments(con=Depends(get_con)):
    return {"experiments": memory.list_all(con)}


@app.post("/api/experiments", dependencies=A)
def add_experiment(body: dict = Body(...), force: bool = False, con=Depends(get_con), actor: str = OPERATOR):
    r = memory.add(con, body, force=force)
    if "id" in r:
        safety.audit(con, actor, "experiment.added", str(r["id"]), {"hypothesis": body.get("hypothesis")})
    return r


@app.get("/api/settings", dependencies=A)
def get_settings(con=Depends(get_con)):
    return {"settings": load_settings(con), "defaults": DEFAULTS}


@app.patch("/api/settings", dependencies=A)
def patch_settings(body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    try:
        new = save_settings(con, body)
    except KeyError as e:
        raise HTTPException(400, str(e)) from e
    safety.audit(con, actor, "settings.changed", "", body)
    return {"settings": new}


@app.post("/api/switches/kill", dependencies=A)
def kill(body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    return safety.set_kill_switch(con, bool(body.get("on")), actor)


@app.post("/api/emergency-stop", dependencies=A)
def emergency(body: dict = Body(...), con=Depends(get_con), actor: str = APPROVER):
    s = load_settings(con)
    return safety.emergency_stop(con, adapters.get(con, s), actor, confirm=bool(body.get("confirm")))


@app.get("/api/audit", dependencies=A)
def audit_log(limit: int = 200, con=Depends(get_con)):
    return {"entries": rows(con, "select * from audit_log order by seq desc limit ?", (min(limit, 1000),)),
            "chain": safety.verify_chain(con)}


@app.post("/api/sweep", dependencies=A)
def run_sweep(con=Depends(get_con), actor: str = OPERATOR):
    from .sweep import sweep
    return sweep(con, source="api")


@app.get("/api/brief", dependencies=A)
def get_brief(polish: bool = False, con=Depends(get_con)):
    return brief.build(con, polish=polish)


# ---------------------------------------------------------------- v0.3: simulator, calibration, negatives, moments
def _ctx(con):
    from .checks.base import Ctx
    return Ctx(con, load_settings(con))


@app.get("/api/simulate", dependencies=A)
def simulate_get(budget: float | None = None, horizon: int | None = None, paths: int | None = None, seed: int | None = None,
                 con=Depends(get_con)):
    """The allocator's plan (for `budget` per day, default today's active budgets) vs the status quo."""
    from .simulate import simulate
    return simulate(_ctx(con), budget=budget, horizon=horizon, paths=min(paths or 1000, 5000), seed=seed)


@app.post("/api/simulate", dependencies=A)
def simulate_post(body: dict = Body(...), con=Depends(get_con)):
    """Body: {"plan": {cell: daily budget}, "horizon": 28, "paths": 1000}. Read-only: nothing is changed."""
    from .simulate import simulate
    plan = body.get("plan")
    if plan is not None and (not isinstance(plan, dict) or any(not isinstance(v, (int, float)) or v < 0 for v in plan.values())):
        raise HTTPException(400, "plan must be {cell: non-negative daily budget}")
    return simulate(_ctx(con), plan=plan, budget=body.get("budget"), horizon=body.get("horizon"),
                    paths=min(int(body.get("paths") or 1000), 5000), seed=body.get("seed"))


@app.get("/api/calibration", dependencies=A)
def calibration_view(con=Depends(get_con)):
    from .calibration import certificate
    hist = rows(con, "select date, n, brier, log_score, realised_false_kill, holdouts from calibration_runs order by date desc limit 60")
    return {"certificate": certificate(con, load_settings(con)), "history": hist}


@app.get("/api/negatives", dependencies=A)
def negatives_view(con=Depends(get_con)):
    from . import negatives
    return {"mined": negatives.mine(con, load_settings(con)),
            "proposals": rows(con, "select * from negative_proposals order by waste_spend desc limit 200")}


@app.get("/api/moments", dependencies=A)
def moments_view(con=Depends(get_con)):
    from . import moments
    t = clock.today(load_settings(con)["general"]["timezone"])
    return [{**m, "status": moments.status(m, t)} for m in moments.all_(con)]


@app.post("/api/moments", dependencies=A)
def moments_add(body: dict = Body(...), con=Depends(get_con), actor: str = OPERATOR):
    from . import moments
    try:
        moments.upsert(con, str(body["id"]), str(body["start"]), str(body["end"]), str(body.get("country") or "*"),
                       str(body.get("type") or "holiday"), str(body.get("label") or ""), str(body.get("template_id") or ""))
    except (KeyError, ValueError) as e:
        raise HTTPException(400, f"bad moment: {e}")
    safety.audit(con, actor, "moment.saved", str(body["id"]), body)
    return {"ok": True}


@app.get("/api/contracts", dependencies=A)
def contracts_view(con=Depends(get_con)):
    from . import contracts
    return {"contracts": rows(con, "select * from loss_contracts order by id desc limit 100"), "receipts": contracts.receipts(con)}


@app.post("/api/adversary", dependencies=A)
def adversary_run(con=Depends(get_con), actor: str = OPERATOR):
    """Replay the rules against hostile scenarios in a sandbox copy (never touches this database or a network)."""
    from . import adversary
    return adversary.run(con)


@app.get("/api/mde", dependencies=A)
def mde(p1: float = 0.02, p2: float = 0.03, cpc: float = 0.5, budget_left: float = 1000.0, arms: int = 2):
    return stats.ab_test_verdict(p1, p2, cpc, budget_left, arms)


@app.get("/api/replay", dependencies=A)
def get_replay(since: str | None = None, until: str | None = None, con=Depends(get_con)):
    return replay.run(con, since, until)


@app.post("/api/import/{kind}", dependencies=A)
async def import_csv(kind: str, request: Request, con=Depends(get_con), actor: str = OPERATOR):
    text = (await request.body()).decode("utf-8", "replace")
    if kind == "spend":
        return {"rows": csv_adapter.import_spend(con, text)}
    if kind == "search-terms":
        return {"rows": csv_adapter.import_search_terms(con, text)}
    raise HTTPException(404, "spend or search-terms")


@app.post("/webhooks/orders")
async def order_webhook(request: Request, con=Depends(get_con)):
    body = await request.body()
    if not webhook.verify(body, request.headers.get("x-moodison-timestamp"), request.headers.get("x-moodison-signature")):
        return JSONResponse({"error": "bad signature"}, status_code=401)
    try:
        return webhook.handle(con, webhook.body_json(body))
    except (ValueError, TypeError) as e:
        return JSONResponse({"error": str(e)}, status_code=400)


@app.post("/mcp", dependencies=A)
async def mcp_endpoint(request: Request, con=Depends(get_con), actor: str = OPERATOR):
    from .mcp import handle
    try:
        msg = await request.json()
    except ValueError:
        return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
    role = principal(request.headers.get("authorization"))[1]
    out = handle(con, msg, actor, can_approve=ROLES[role] >= ROLES["approver"])
    return JSONResponse(out) if out is not None else JSONResponse({}, status_code=202)
