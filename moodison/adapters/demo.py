"""Demo adapter: reads and writes the local `campaigns` table. Used by the demo data, tests and replays.

It behaves like a real network for the safety kernel: pause and budget changes take effect, and
`verify` re-reads the stored state.
"""
from __future__ import annotations

from .. import clock
from ..db import rows
from .base import Adapter, CampaignState, ChangeResult


class DemoAdapter(Adapter):
    name = "demo"

    def __init__(self, con):
        self.con = con
        self.calls: list[tuple] = []   # (action, campaign_id, idempotency_key), for tests

    def read_campaigns(self, date_from, date_to):
        out = []
        for c in rows(self.con, "select * from campaigns"):
            m = self.con.execute("select coalesce(sum(spend),0) s, coalesce(sum(impressions),0) i, coalesce(sum(clicks),0) k"
                                 " from daily_metrics where campaign_id=? and date between ? and ?",
                                 (c["id"], date_from, date_to)).fetchone()
            out.append(CampaignState(id=c["id"], platform=c["platform"], name=c["name"], status=c["status"],
                                     daily_budget=c["daily_budget"], budget_type=c["budget_type"], account=c["account"] or "",
                                     spend=m["s"], impressions=m["i"], clicks=m["k"]))
        return out

    def get_campaign(self, campaign_id, date=None):
        c = self.con.execute("select * from campaigns where id=?", (campaign_id,)).fetchone()
        if not c:
            return None
        return CampaignState(id=c["id"], platform=c["platform"], name=c["name"], status=c["status"],
                             daily_budget=c["daily_budget"], budget_type=c["budget_type"])

    def _seen(self, key):
        return any(k == key for _, _, k in self.calls)

    def pause(self, campaign_id, idempotency_key):
        if not self._seen(idempotency_key):
            self.calls.append(("pause", campaign_id, idempotency_key))
            self.con.execute("update campaigns set status='paused', updated_at=? where id=?", (clock.iso(), campaign_id))
        return ChangeResult(True, "demo: paused")

    def resume(self, campaign_id, idempotency_key):
        if not self._seen(idempotency_key):
            self.calls.append(("resume", campaign_id, idempotency_key))
            self.con.execute("update campaigns set status='active', updated_at=? where id=?", (clock.iso(), campaign_id))
        return ChangeResult(True, "demo: enabled")

    def set_budget(self, campaign_id, daily_budget, idempotency_key):
        if not self._seen(idempotency_key):
            self.calls.append(("set_budget", campaign_id, idempotency_key))
            self.con.execute("update campaigns set daily_budget=?, updated_at=? where id=?", (daily_budget, clock.iso(), campaign_id))
        return ChangeResult(True, f"demo: daily budget {daily_budget:.2f}")

    def create_campaign(self, spec, idempotency_key):
        """Create the campaign paused in the local table (idempotent on the key)."""
        cid = "fx-" + spec["cell_id"]
        if not self._seen(idempotency_key):
            self.calls.append(("create", cid, idempotency_key))
            self.con.execute("insert or ignore into campaigns(id, platform, account, name, cell, status, daily_budget, budget_type,"
                             " currency, updated_at) values(?,?,?,?,?,?,?,?,?,?)",
                             (cid, spec["network"], spec.get("account") or "", spec["name"], spec["cell_id"], "paused",
                              spec["daily_budget"], "daily", "USD", clock.iso()))
        return ChangeResult(True, "demo: created paused", cid)
