"""A rate-limit-aware job queue for network writes and reads, on SQLite.

Priorities (lower runs first): stop 0 > verify 1 > cut 2 > read 3 > launch 4 (create, resume).
A launch of 5,000 campaigns can never delay an emergency pause: each (network, account) has a token
bucket split into lanes (safety 20%, read 30%, launch 50% of its requests per second by default), and
safety jobs may also borrow from the other lanes.

Jobs carry an idempotency key (unique), are claimed with a lease (a crashed worker's job returns to the
queue when the lease ends), and retry with exponential backoff plus jitter, honouring a network's
Retry-After. After `max_attempts` a job is 'failed' and shows on the dashboard.
"""
from __future__ import annotations

import datetime as dt
import json
import random

from . import clock
from .db import one, rows, tx

PRIORITY = {"stop": 0, "verify": 1, "cut": 2, "read": 3, "create": 4, "resume": 4, "launch": 4}
LANE = {"stop": "safety", "verify": "safety", "cut": "safety", "read": "read", "create": "launch", "resume": "launch",
        "launch": "launch"}


class RetryAfter(Exception):
    """Raise from an executor when the network says 'slow down' (HTTP 429 with Retry-After)."""

    def __init__(self, seconds: float, msg: str = "rate limited"):
        super().__init__(msg)
        self.seconds = float(seconds)


def enqueue(con, kind: str, network: str, account: str, payload: dict, idem_key: str, batch_id: str = "") -> int | None:
    """Queue a job once per idempotency key. Returns the job id (existing or new)."""
    if kind not in PRIORITY:
        raise ValueError(f"unknown job kind: {kind}")
    with tx(con):
        con.execute("insert or ignore into jobs(priority, kind, network, account, payload, idem_key, state, created_at,"
                    " not_before, batch_id) values(?,?,?,?,?,?, 'queued', ?, ?, ?)",
                    (PRIORITY[kind], kind, network, account or "", json.dumps(payload, sort_keys=True), idem_key, clock.iso(),
                     clock.iso(), batch_id))
        r = one(con, "select id from jobs where idem_key=?", (idem_key,))
    return r["id"] if r else None


class Bucket:
    """A token bucket: `rate` tokens per second, holding at most `burst`."""

    def __init__(self, rate: float, burst: float | None = None):
        self.rate = max(rate, 1e-6)
        self.burst = burst if burst is not None else max(1.0, rate * 2)
        self.tokens = self.burst
        self.t = clock.now().timestamp()

    def take(self, now: float | None = None) -> bool:
        now = clock.now().timestamp() if now is None else now
        self.tokens = min(self.burst, self.tokens + (now - self.t) * self.rate)
        self.t = now
        if self.tokens >= 1:
            self.tokens -= 1
            return True
        return False


class Runner:
    """Claims and runs jobs. `executors` maps kind -> fn(con, job_dict, payload) -> dict (raise to retry)."""

    def __init__(self, con, executors: dict, s: dict, worker: str = "w1", rng: random.Random | None = None):
        self.con, self.ex, self.s, self.worker = con, executors, s, worker
        self.J = s["jobs"]
        self.buckets: dict = {}
        self.rng = rng or random.Random(7)
        self.qps = {r["network"]: r["qps"] for r in rows(con, "select network, qps from network_limits") if r["qps"]}

    def bucket(self, network: str, account: str, lane: str) -> Bucket:
        k = (network, account, lane)
        if k not in self.buckets:
            q = self.qps.get(network, 1.0)
            self.buckets[k] = Bucket(q * self.J["lanes"][lane])
        return self.buckets[k]

    def _has_token(self, job) -> bool:
        lane = LANE[job["kind"]]
        if self.bucket(job["network"], job["account"], lane).take():
            return True
        if lane == "safety":       # stops may borrow capacity from the other lanes
            return any(self.bucket(job["network"], job["account"], ln).take() for ln in ("read", "launch"))
        return False

    def reclaim(self) -> int:
        """Return jobs whose lease has ended (crashed worker) to the queue."""
        cur = self.con.execute("update jobs set state='queued', lease_until=null where state='running' and lease_until<?",
                               (clock.iso(),))
        return cur.rowcount

    def run_once(self, limit: int = 100) -> dict:
        """Run what the buckets allow now, highest priority first. Returns counts."""
        self.reclaim()
        done = failed = retried = throttled = 0
        now = clock.iso()
        for job in rows(self.con, "select * from jobs where state='queued' and (not_before is null or not_before<=?)"
                                  " order by priority, id limit ?", (now, limit)):
            if not self._has_token(job):
                throttled += 1
                continue
            lease = clock.iso(clock.now() + dt.timedelta(seconds=self.J["lease_seconds"]))
            claimed = self.con.execute("update jobs set state='running', lease_until=?, attempts=attempts+1 where id=? and"
                                       " state='queued'", (lease, job["id"])).rowcount
            if not claimed:
                continue
            try:
                res = self.ex[job["kind"]](self.con, job, json.loads(job["payload"] or "{}"))
                self.con.execute("update jobs set state='done', done_at=?, result=?, lease_until=null where id=?",
                                 (clock.iso(), json.dumps(res, default=str)[:2000], job["id"]))
                done += 1
            except Exception as e:  # noqa: BLE001 - every failure is recorded and retried
                attempts = job["attempts"] + 1
                if attempts >= self.J["max_attempts"]:
                    self.con.execute("update jobs set state='failed', done_at=?, result=?, lease_until=null where id=?",
                                     (clock.iso(), f"{type(e).__name__}: {e}"[:500], job["id"]))
                    self._on_failed(job)
                    failed += 1
                    continue
                wait = e.seconds if isinstance(e, RetryAfter) else \
                    self.J["backoff_base_seconds"] * 2 ** (attempts - 1) * (0.5 + self.rng.random())
                self.con.execute("update jobs set state='queued', not_before=?, result=?, lease_until=null where id=?",
                                 (clock.iso(clock.now() + dt.timedelta(seconds=wait)), f"retry: {type(e).__name__}: {e}"[:500],
                                  job["id"]))
                retried += 1
        return {"done": done, "failed": failed, "retried": retried, "throttled": throttled}

    def _on_failed(self, job):
        if job["kind"] == "create":
            p = json.loads(job["payload"] or "{}")
            self.con.execute("update factory_cells set state='failed', updated_at=? where cell_id=?", (clock.iso(), p.get("cell_id")))


def default_executors(adapter) -> dict:
    """Wire the factory and safety kernel to job kinds."""
    from . import factory

    def create(con, job, p):
        return factory.create_cell(con, adapter, p["cell_id"])

    def resume(con, job, p):
        r = factory.resume_cell(con, adapter, p)
        if not r.get("ok") and r.get("status") not in ("unknown", "unverified"):
            return r            # a cap block is a final answer, not something to retry
        return r

    def stop(con, job, p):
        st = adapter.get_campaign(p["campaign_id"])
        if st and st.status != "paused":
            adapter.pause(p["campaign_id"], job["idem_key"])
        con.execute("update factory_cells set state='retired', retired_at=? where cell_id=?", (clock.iso(), p.get("cell_id")))
        con.execute("update cells set state='retired' where cell=?", (p.get("cell_id"),))
        return {"ok": True}

    def verify(con, job, p):
        return factory.verify_batch(con, adapter, p["batch_id"])

    return {"create": create, "resume": resume, "stop": stop, "verify": verify}


def queue_summary(con) -> list[dict]:
    return rows(con, "select kind, state, count(*) n from jobs group by kind, state order by min(priority), kind, state")
