"""The adapter contract. One small interface per ad network; the safety kernel only talks to this.

Every adapter must read; mutations are optional. An adapter that cannot mutate raises
`NotSupported` with the manual route, and the proposal stays approved for a person to apply by hand.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field


class NotSupported(Exception):
    """The network (or this adapter) cannot do this change through an API. The message says how to do it by hand."""


@dataclass
class CampaignState:
    id: str
    platform: str
    name: str = ""
    status: str = ""                 # active | paused | removed | ...
    daily_budget: float | None = None
    budget_type: str | None = "daily"
    account: str = ""
    currency: str = "USD"
    spend: float = 0.0               # in the requested date range
    impressions: int = 0
    clicks: int = 0
    reach: int = 0
    conversions: float = 0.0
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SearchTermRow:
    date: str
    platform: str
    campaign_id: str
    term: str
    clicks: int = 0
    impressions: int = 0
    spend: float = 0.0
    conversions: float = 0.0


@dataclass
class ChangeResult:
    ok: bool
    message: str
    external_id: str | None = None


class Adapter:
    """Base class. Subclasses set `name` and implement at least read_campaigns."""

    name = "base"
    feed_kind = "api"                # api | csv : decides the freshness limit

    def read_campaigns(self, date_from: str, date_to: str) -> list[CampaignState]:
        raise NotImplementedError

    def read_search_terms(self, date_from: str, date_to: str) -> list[SearchTermRow]:
        return []

    cache_seconds = 30.0

    def get_campaign(self, campaign_id: str, date: str | None = None) -> CampaignState | None:
        """Current state of one campaign. Default: today's campaign list, cached for `cache_seconds`
        (so 50 approvals do not list the account 50 times). Every mutation calls `invalidate()`."""
        import time
        from .. import clock
        d = date or clock.now().date().isoformat()
        cache = getattr(self, "_list_cache", None)
        if not cache or cache[0] != d or time.monotonic() - cache[1] > self.cache_seconds:
            cache = (d, time.monotonic(), {c.id: c for c in self.read_campaigns(d, d)})
            self._list_cache = cache
        return cache[2].get(campaign_id)

    def invalidate(self) -> None:
        self._list_cache = None

    def pause(self, campaign_id: str, idempotency_key: str) -> ChangeResult:
        raise NotSupported(f"{self.name}: pause the campaign by hand in the network's ads manager")

    def set_budget(self, campaign_id: str, daily_budget: float, idempotency_key: str) -> ChangeResult:
        raise NotSupported(f"{self.name}: change the daily budget by hand in the network's ads manager")

    def resume(self, campaign_id: str, idempotency_key: str) -> ChangeResult:
        raise NotSupported(f"{self.name}: enable the campaign by hand in the network's ads manager")

    def create_campaign(self, spec: dict, idempotency_key: str) -> ChangeResult:
        """Create one campaign PAUSED from a factory spec (name, network, account, daily_budget, utm, copy).
        Returns ChangeResult with external_id = the new campaign id."""
        raise NotSupported(f"{self.name}: create the campaign by hand (paused) from the batch manifest")

    def verify(self, campaign_id: str, expected: dict) -> bool:
        """Re-read the campaign and check that every expected field matches."""
        st = self.get_campaign(campaign_id)
        if not st:
            return False
        d = st.to_dict()
        for k, v in expected.items():
            if isinstance(v, float) and d.get(k) is not None:
                if abs(float(d[k]) - v) > 0.01:
                    return False
            elif d.get(k) != v:
                return False
        return True
