"""MCP endpoint (JSON-RPC 2.0 over HTTP POST /mcp) so an agent can work through typed tools.

The agent can read and reject staged proposals. It cannot create arbitrary changes, bypass caps or
touch the kill switch. It can approve only when MOODISON_MCP_APPROVE=1 AND its token has the
approver role: by default a person approves on the dashboard.
"""
from __future__ import annotations

import json
import os

from . import __version__, adapters, brief, ledger, safety, stats
from .config import load as load_settings
from .db import rows
from .decisions import cell_decisions

TOOLS = [
    {"name": "list_findings", "description": "Open findings, most severe first.",
     "inputSchema": {"type": "object", "properties": {"severity": {"type": "string", "enum": ["critical", "warning", "info"]}}}},
    {"name": "list_proposals", "description": "Staged changes waiting for approval, with before/after.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "approve", "description": "Approve and execute one staged proposal (re-checks state, caps and freshness).",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}}, "required": ["id"]}},
    {"name": "reject", "description": "Reject one staged proposal.",
     "inputSchema": {"type": "object", "properties": {"id": {"type": "integer"}, "note": {"type": "string"}}, "required": ["id"]}},
    {"name": "ledger_summary", "description": "Spend, contribution and profit by cell and channel.",
     "inputSchema": {"type": "object", "properties": {"since": {"type": "string"}, "until": {"type": "string"}}}},
    {"name": "decisions", "description": "Kill / wait / hold / scale per cell with probabilities and dollars to the next decision.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "mde", "description": "Sample size and affordability of an A/B test on conversion rate.",
     "inputSchema": {"type": "object", "properties": {"p1": {"type": "number"}, "p2": {"type": "number"}, "cpc": {"type": "number"},
                                                      "budget_left": {"type": "number"}}, "required": ["p1", "p2", "cpc", "budget_left"]}},
    {"name": "brief", "description": "Today's brief in Markdown, built from ledger numbers.",
     "inputSchema": {"type": "object", "properties": {}}},
]


def mcp_can_approve(role_ok: bool) -> bool:
    return role_ok and os.environ.get("MOODISON_MCP_APPROVE", "0") == "1"


def _call(con, name: str, a: dict, actor: str, can_approve: bool = False):
    s = load_settings(con)
    if name == "list_findings":
        q = "select id, check_id, severity, target, cell, title, detail, last_seen from findings where status='open'"
        return rows(con, q + (" and severity=?" if a.get("severity") else ""), (a["severity"],) if a.get("severity") else ())
    if name == "list_proposals":
        return rows(con, "select id, check_id, action, target, before, after, reason, kind, expires_at from proposals where status='staged'")
    if name == "approve":
        if not mcp_can_approve(can_approve):
            raise PermissionError("approval over MCP is off: a person approves on the dashboard "
                                  "(or set MOODISON_MCP_APPROVE=1 and use an approver token)")
        return safety.approve(con, int(a["id"]), actor, adapters.get(con, s), s=s)
    if name == "reject":
        return safety.reject(con, int(a["id"]), actor, a.get("note", ""))
    if name == "ledger_summary":
        return ledger.summary(con, a.get("since"), a.get("until"))
    if name == "decisions":
        return cell_decisions(con, s)
    if name == "mde":
        return stats.ab_test_verdict(float(a["p1"]), float(a["p2"]), float(a["cpc"]), float(a["budget_left"]))
    if name == "brief":
        return brief.build(con)["markdown"]
    raise KeyError(name)


def handle(con, msg: dict, actor: str = "mcp", can_approve: bool = False) -> dict | None:
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}

    def ok(result):
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    def err(code, message):
        return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}

    if method == "initialize":
        return ok({"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                   "serverInfo": {"name": "moodison", "version": __version__}})
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        try:
            res = _call(con, name, params.get("arguments") or {}, actor, can_approve)
        except KeyError as e:
            return err(-32602, f"unknown tool or missing argument: {e}")
        except PermissionError as e:
            return err(-32001, str(e))
        except (ValueError, TypeError) as e:
            return err(-32602, str(e))
        text = res if isinstance(res, str) else json.dumps(res, default=str)
        return ok({"content": [{"type": "text", "text": text}], "isError": False})
    return err(-32601, f"method not found: {method}")
