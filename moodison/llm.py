"""Model router through Runware's OpenAI-compatible chat API. Optional: every feature works without it.

Rules decide and compute; models only write. Tiers:
  rules  -> no model (all arithmetic, all checks, all decisions)
  small  -> classification and polishing (search-term triage, daily brief wording)
  strong -> weekly review, landing-page and ad-copy drafts
  max    -> rare strategy questions
Each tier has a fallback chain. A daily model budget (settings.llm.daily_budget_usd) stops calls once spent.
`polish()` refuses any model text that contains a number not present in the source text.
Key: RUNWARE_API_KEY in the environment. Never logged, never stored.
"""
from __future__ import annotations

import os
import re

import httpx

from . import clock
from .config import load as load_settings

URL = os.environ.get("RUNWARE_CHAT_URL", "https://api.runware.ai/v1/chat/completions")

TIERS = {
    "rules": [],
    "small": ["google-gemini-3-8-flash", "deepseek-v4-1-flash-1214"],
    "strong": ["anthropic-claude-sonnet-5-6", "google-gemini-4-hydrogen"],
    "max": ["anthropic-claude-opus-5-6", "anthropic-claude-sonnet-5-6"],
}
# USD per million tokens (input, output), from Runware's /v1/models catalogue on 30 Dec 2026.
# Unknown models are costed at a conservative (15, 75) by the budget guard.
PRICES = {"google-gemini-3-8-flash": (0.75, 3.75), "deepseek-v4-1-flash-1214": (0.15, 0.60),
          "google-gemini-4-hydrogen": (1.5, 7.5), "anthropic-claude-sonnet-5-6": (2.0, 10.0),
          "anthropic-claude-opus-5-6": (4.0, 20.0)}


def _body(model: str, messages: list[dict], max_tokens: int) -> dict:
    """Request body. Claude 5.x on Runware rejects `temperature`, so it is only sent to other models."""
    b = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if not model.startswith("anthropic-"):
        b["temperature"] = 0.2
    return b


class BudgetExceeded(Exception):
    pass


def key() -> str:
    return os.environ.get("RUNWARE_API_KEY", "").strip()


def spent_today(con) -> float:
    """Spent today plus the worst case of calls still in flight (reservations)."""
    d = clock.today("UTC")
    r = con.execute("select coalesce(sum(cost),0) c from model_usage where day=?", (d,)).fetchone()
    h = con.execute("select coalesce(sum(amount),0) a from llm_reservations where day=? and status='held'", (d,)).fetchone()
    return float(r["c"]) + float(h["a"])


def max_cost(model: str, messages: list[dict], max_tokens: int) -> float:
    """Worst-case cost of one call: prompt tokens estimated at 1 per 3 characters, full completion."""
    chars = sum(len(str(m.get("content") or "")) for m in messages)
    return _cost(model, chars // 3 + 50, max_tokens)


def reserve(con, purpose: str, amount: float, budget: float) -> int | None:
    """Reserve `amount` of today's model budget atomically. None when it would exceed the budget."""
    from .db import tx
    with tx(con):
        if spent_today(con) + amount > budget:
            return None
        con.execute("insert into llm_reservations(day, purpose, amount, status, created_at) values(?,?,?,'held',?)",
                    (clock.today("UTC"), purpose, amount, clock.iso()))
        return con.execute("select last_insert_rowid()").fetchone()[0]


def release(con, rid: int | None) -> None:
    if rid:
        con.execute("update llm_reservations set status='released' where id=?", (rid,))


def _cost(model: str, pt: int, ct: int) -> float:
    i, o = PRICES.get(model, (15.0, 75.0))
    return (pt * i + ct * o) / 1e6


def chat(con, messages: list[dict], tier: str = "small", purpose: str = "", max_tokens: int = 800,
         client: httpx.Client | None = None) -> str | None:
    """Return the model's text, or None when no key, the tier is 'rules', or every model failed."""
    s = load_settings(con)
    if tier == "rules" or not s["llm"]["enabled"] or not (key() or client):
        return None
    budget = s["llm"]["daily_budget_usd"]
    if spent_today(con) >= budget:
        raise BudgetExceeded(f"model budget of ${budget:.2f} for today is spent")
    cl = client or httpx.Client(timeout=60)
    for model in TIERS[tier]:
        # reserve the worst case first, so parallel calls cannot overrun the daily budget together
        rid = reserve(con, purpose, max_cost(model, messages, max_tokens), budget)
        if rid is None:
            raise BudgetExceeded(f"model budget of ${budget:.2f} for today would be exceeded")
        try:
            r = cl.post(URL, headers={"Authorization": f"Bearer {key()}", "Content-Type": "application/json"},
                        json=_body(model, messages, max_tokens))
            r.raise_for_status()
            d = r.json()
            text = d["choices"][0]["message"]["content"]
            u = d.get("usage") or {}
            pt, ct = int(u.get("prompt_tokens") or 0), int(u.get("completion_tokens") or 0)
            con.execute("insert into model_usage values(?,?,?,?,?,?,?,?,1)",
                        (clock.iso(), clock.today("UTC"), model, tier, purpose, pt, ct, _cost(model, pt, ct)))
            release(con, rid)
            return text
        except Exception as e:  # noqa: BLE001 - try the next model in the chain
            release(con, rid)
            con.execute("insert into model_usage values(?,?,?,?,?,0,0,0,0)", (clock.iso(), clock.today("UTC"), model, tier,
                                                                             f"{purpose} error {type(e).__name__}"))
            continue
    return None


_NUM = re.compile(r"(-?)(\$?)(\d[\d,]*(?:\.\d+)?)(%?)")


def numbers(text: str) -> set[str]:
    """Typed number tokens: "$5" -> "$5", "5%" -> "5%", "5" -> "5". $5 and 5% are different numbers."""
    out = set()
    for sign, cur, num, pct in _NUM.findall(text):
        n = num.replace(",", "").rstrip(".")
        if "." in n:
            n = n.rstrip("0").rstrip(".") or "0"
        out.add(f"{sign}{cur}{n}{pct}")
    return out


def numbers_preserved(source: str, polished: str) -> bool:
    """True when every number in the polished text appears in the source with the same unit
    (models never do arithmetic, and must not turn $5 into 5%)."""
    return numbers(polished) <= numbers(source)


def polish(con, text: str, instruction: str, tier: str = "small", client=None) -> tuple[str, str]:
    """Ask a model to rewrite `text` more clearly. Returns (text, how): how is 'model', 'rules' or a reason."""
    try:
        out = chat(con, [{"role": "system", "content": instruction + " Keep every number exactly as written. Add no new numbers."},
                         {"role": "user", "content": text}], tier=tier, purpose="polish", client=client)
    except BudgetExceeded as e:
        return text, str(e)
    if not out:
        return text, "rules"
    if not numbers_preserved(text, out):
        return text, "model output changed numbers: kept the rules text"
    return out, "model"
