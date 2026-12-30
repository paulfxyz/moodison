"""Zernio Ads API adapter (one API for Google, Microsoft, Meta, Reddit and more).

Endpoints used (base https://api.zernio.com/v2, header `Authorization: Bearer <ZERNIO_API_KEY>`):
- GET   /ad-accounts/all/campaigns?fromDate&toDate&limit&cursor
        -> data[].{id, platformCampaignId, platform, campaignName, status, currency, metrics{...}, budget?}
- PATCH /campaigns/{id}   {"status": "paused"}       (optional ?stage=true -> 202 ad_change {id})
- POST  /ads/changes/{id}/confirm                       (confirms a staged change)
Budget changes use PATCH /campaigns/{id} {"budget": {"amount", "type"}}. TODO: confirm this body shape
against Zernio's API reference before turning on budget proposals for real accounts.

The key is read from the environment (ZERNIO_API_KEY) or a key file (ZERNIO_KEY_FILE); it is never logged.
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx

from .base import Adapter, CampaignState, ChangeResult, NotSupported

BASE = os.environ.get("ZERNIO_URL", "https://api.zernio.com/v2").rstrip("/")

_PLATFORM = {"googleads": "google", "google_ads": "google", "microsoftads": "microsoft", "microsoft_ads": "microsoft",
             "bing": "microsoft", "facebook": "meta", "metaads": "meta", "instagram": "meta", "redditads": "reddit"}


def api_key() -> str:
    k = os.environ.get("ZERNIO_API_KEY", "").strip()
    f = os.environ.get("ZERNIO_KEY_FILE")
    if not k and f and Path(f).exists():
        k = Path(f).read_text().strip()
    return k


def norm_platform(p: str | None) -> str:
    p = (p or "").lower().replace(" ", "")
    return _PLATFORM.get(p, p)


def _budget(c: dict):
    b = c.get("budget") or c.get("dailyBudget")
    if isinstance(b, dict):
        return (float(b.get("amount") or 0) or None), (b.get("type") or "daily")
    if isinstance(b, (int, float)):
        return float(b), "daily"
    return None, None


def _status(s: str | None) -> str:
    s = (s or "").lower()
    return {"enabled": "active", "delivering": "active", "running": "active"}.get(s, s)


class ZernioAdapter(Adapter):
    name = "zernio"

    def __init__(self, key: str | None = None, client: httpx.Client | None = None, two_step: bool | None = None):
        self.key = key or api_key()
        if not self.key and client is None:
            raise RuntimeError("ZERNIO_API_KEY is not set")
        self.client = client or httpx.Client(base_url=BASE, timeout=40)
        self.two_step = os.environ.get("ZERNIO_TWO_STEP", "0") == "1" if two_step is None else two_step

    def _req(self, method: str, path: str, *, params=None, json=None, idem: str | None = None) -> httpx.Response:
        h = {"Authorization": f"Bearer {self.key}", "Accept": "application/json", "User-Agent": "moodison/0.2"}
        if idem:
            h["Idempotency-Key"] = idem
        r = self.client.request(method, path, params=params, json=json, headers=h)
        r.raise_for_status()
        return r

    @staticmethod
    def _state(c: dict) -> CampaignState:
        m = c.get("metrics") or {}
        amt, typ = _budget(c)
        return CampaignState(
            id=str(c.get("id")), platform=norm_platform(c.get("platform")), name=c.get("campaignName") or "",
            status=_status(c.get("status")), daily_budget=amt if typ in (None, "daily") else None, budget_type=typ,
            account=str(c.get("adAccountId") or ""), currency=c.get("currency") or "USD",
            spend=float(m.get("spend") or 0), impressions=int(m.get("impressions") or 0),
            clicks=int(m.get("clicks") or 0), reach=int(m.get("reach") or 0),
            conversions=float(m.get("conversions") or 0),
            extra={"platformCampaignId": c.get("platformCampaignId")})

    def read_campaigns(self, date_from, date_to, max_pages: int = 10000):
        """Every campaign, following the cursor until `hasMore` is false.

        A partial list would make missing campaigns look paused or absent, so an incomplete read
        (cursor loop, page limit, missing cursor while hasMore) raises instead of returning.
        """
        out, cursor, seen = [], None, set()
        for _ in range(max_pages):
            q = {"fromDate": date_from, "toDate": date_to, "limit": 100}
            if cursor:
                q["cursor"] = cursor
            d = self._req("GET", "/ad-accounts/all/campaigns", params=q).json()
            out += [self._state(c) for c in d.get("data") or []]
            pg = d.get("pagination") or {}
            if not pg.get("hasMore"):
                return out
            cursor = pg.get("nextCursor")
            if not cursor:
                raise RuntimeError("Zernio says hasMore but sent no cursor: campaign list incomplete")
            if cursor in seen:
                raise RuntimeError("Zernio cursor loop: campaign list incomplete")
            seen.add(cursor)
        raise RuntimeError(f"Zernio campaign list longer than {max_pages} pages: incomplete")

    def get_campaign(self, campaign_id, date=None):
        """GET /campaigns/{id} when Zernio serves it (endpoint not confirmed); else the cached list."""
        if not getattr(self, "_no_single", False):
            try:
                d = self._req("GET", f"/campaigns/{campaign_id}").json()
                c = d.get("data", d) if isinstance(d, dict) else None
                if isinstance(c, dict) and str(c.get("id")) == str(campaign_id):
                    return self._state(c)
            except httpx.HTTPStatusError as e:
                if e.response.status_code in (404, 405, 501):
                    self._no_single = True
                else:
                    raise
            except ValueError:
                self._no_single = True
        return super().get_campaign(campaign_id, date)

    def _patch(self, campaign_id: str, body: dict, idem: str) -> ChangeResult:
        if self.two_step:
            r = self._req("PATCH", f"/campaigns/{campaign_id}", params={"stage": "true"}, json=body, idem=idem)
            change = (r.json() or {}).get("id")
            if not change:
                raise RuntimeError("Zernio staged no change id")
            self._req("POST", f"/ads/changes/{change}/confirm", idem=idem + ":confirm")
            return ChangeResult(True, f"Zernio staged and confirmed change {change}", change)
        r = self._req("PATCH", f"/campaigns/{campaign_id}", json=body, idem=idem)
        return ChangeResult(True, f"Zernio {r.status_code}")

    def pause(self, campaign_id, idempotency_key):
        return self._patch(campaign_id, {"status": "paused"}, idempotency_key)

    def resume(self, campaign_id, idempotency_key):
        return self._patch(campaign_id, {"status": "active"}, idempotency_key)

    def set_budget(self, campaign_id, daily_budget, idempotency_key):
        if os.environ.get("ZERNIO_BUDGET_WRITES", "0") != "1":
            raise NotSupported("Budget writes through Zernio are off until the body shape is confirmed "
                               "(set ZERNIO_BUDGET_WRITES=1). Change the budget by hand.")
        return self._patch(campaign_id, {"budget": {"amount": round(daily_budget, 2), "type": "daily"}}, idempotency_key)
