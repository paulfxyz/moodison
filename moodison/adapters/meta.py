"""Direct Meta adapter (stub).

Zernio covers meta today. A direct adapter removes the dependency on one vendor: if Zernio is down,
reads and pauses must still work. Implement the base contract:

TODO:
- read_campaigns: daily spend, impressions, clicks, status and daily budget per campaign.
- read_search_terms (search networks only).
- pause / resume / set_budget with the network's own idempotency or a request id.
- verify: re-read after each change.
Until then this adapter raises NotSupported, so every proposal falls back to the manual route.
"""
from __future__ import annotations

from .base import Adapter, NotSupported


class MetaAdapter(Adapter):
    name = "meta"

    def read_campaigns(self, date_from, date_to):
        raise NotSupported("meta: direct API adapter not built yet; use Zernio or the CSV import")
