"""Generic signed purchase webhook.

The shop (or any order system) POSTs JSON to /webhooks/orders with two headers:
  X-Moodison-Timestamp: unix seconds
  X-Moodison-Signature: sha256=<hex HMAC-SHA256 of "<timestamp>.<raw body>" with MOODISON_WEBHOOK_SECRET>
Requests older than 5 minutes are refused (replay protection); retries are safe because order events
are deduplicated on (order_id, event_type, ref).

Body: {"type": "purchase"|"refund"|"partial_refund"|"heartbeat", "order_id", "ts", "sku", "qty",
       "gross", "discount", "tax", "amount", "currency", "coupon", "click_id", "click_ts",
       "utm_source", "utm_medium", "utm_campaign", "cell", "partner_id", "ref"}
A "heartbeat" event keeps the orders feed fresh when there are no sales.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import time

from .. import freshness
from ..cells import cell_from_name
from ..ledger import OrderEvent, record

MAX_SKEW = 300


def secret() -> str:
    return os.environ.get("MOODISON_WEBHOOK_SECRET", "")


def sign(body: bytes, ts: int | str, key: str) -> str:
    return "sha256=" + hmac.new(key.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()


def verify(body: bytes, ts: str | None, signature: str | None, key: str | None = None, now: float | None = None) -> bool:
    key = secret() if key is None else key
    if not key or not ts or not signature:
        return False
    try:
        if abs((now or time.time()) - int(ts)) > MAX_SKEW:
            return False
    except ValueError:
        return False
    return hmac.compare_digest(sign(body, ts, key), signature)


def handle(con, payload: dict) -> dict:
    """Store one webhook event. Returns {"stored": bool, "duplicate": bool}."""
    kind = payload.get("type") or "purchase"
    if kind == "heartbeat":
        freshness.mark(con, "orders", "webhook")
        return {"stored": False, "duplicate": False, "heartbeat": True}
    fields = {k: payload[k] for k in OrderEvent.__dataclass_fields__ if k in payload and k not in ("event_type", "raw")}
    if not fields.get("cell") and payload.get("utm_campaign"):
        fields["cell"] = cell_from_name(payload["utm_campaign"])
    e = OrderEvent(event_type=kind, raw=payload, **fields)
    e.order_id = str(e.order_id)
    stored = record(con, e)          # raises ValueError on a malformed event: the feed is NOT marked fresh
    freshness.mark(con, "orders", "webhook")
    return {"stored": stored, "duplicate": not stored}


def body_json(body: bytes) -> dict:
    return json.loads(body.decode() or "{}")
