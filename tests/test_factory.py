"""Campaign factory, job queue and finding roll-ups."""
import datetime as dt
import json

import pytest

from moodison import clock, factory, jobs, rollup
from moodison.adapters.demo import DemoAdapter
from moodison.config import load
from moodison.db import one, rows
from moodison.seed import DEMO_TEMPLATE


def _batch(con):
    return one(con, "select * from batches order by created_at desc limit 1")


def _batch_cells(con, first=False):
    return one(con, "select cells from batches order by rowid limit 1")["cells"]


def _drain(con, runner, rounds=300):
    for _ in range(rounds):
        r = runner.run_once()
        if not (r["done"] or r["throttled"] or r["retried"]):
            return
        clock.freeze(clock.now() + dt.timedelta(seconds=2))


def test_cell_id_is_stable_and_names_fit():
    t = factory.parse_template(DEMO_TEMPLATE)
    combo = {"package": "ca4", "country": "CA", "moment": "holidays", "audience": "family", "language": "en",
             "angle": "value", "network": "google"}
    a, b = factory.cell_id(t, combo), factory.cell_id(t, dict(reversed(list(combo.items()))))
    assert a == b and a.startswith("c") and len(a) == 13
    assert factory.cell_id({**t, "version": 2}, combo) != a
    long = {**combo, "angle": "x" * 200, "moment": "m" * 80}
    name = factory.campaign_name(t, long, a)
    assert len(name) <= 120 and name.endswith("|" + a)
    from moodison.cells import cell_from_name
    assert cell_from_name(name) == a


def test_explosion_control_and_exclusions():
    t = factory.parse_template({**DEMO_TEMPLATE, "axes": {**DEMO_TEMPLATE["axes"], "country": [f"C{i}" for i in range(60)],
                                                          "angle": [f"a{i}" for i in range(40)]}})
    combos, size = factory.enumerate_combos(t, max_enumerate=5000)
    assert size > 5000 and len(combos) <= 5000 + 200
    seen = {c["country"] for c in combos}
    assert len(seen) == 60                                    # stratified: every level appears
    t2 = factory.parse_template(DEMO_TEMPLATE)
    combos2, _ = factory.enumerate_combos(t2, 10 ** 6)
    assert not any(c["country"] == "US" and c["language"] == "fr" for c in combos2)


def test_selection_limits_angles_per_slot():
    t = factory.parse_template(DEMO_TEMPLATE)
    combos, _ = factory.enumerate_combos(t, 10 ** 6)
    picked = factory.select(combos, 200, 0.2, 2)
    by_slot = {}
    for c in picked:
        by_slot.setdefault(factory.slot(c), set()).add(c["angle"])
    assert max(len(v) for v in by_slot.values()) <= 2


def test_dedupe_across_batches(demo):
    again = factory.build_batch(demo, DEMO_TEMPLATE)
    # the same template again: the cells it picks were not made before
    assert again["skipped"]["duplicate"] >= _batch_cells(demo, first=True)
    fps = [r["fingerprint"] for r in rows(demo, "select fingerprint from factory_cells")]
    assert len(fps) == len(set(fps))
    # a second template producing the same auctions is deduped too
    other = {**DEMO_TEMPLATE, "id": "same-auctions", "copy": {"headline": "different words entirely here"}}
    r = factory.build_batch(demo, other)
    assert r["skipped"]["duplicate"] > 0


def test_near_duplicate_copy_is_skipped():
    a = factory.shingles("ca4 eSIM for family trips: value pack now")
    b = factory.shingles("ca4 eSIM for family trips: value pack now")
    assert factory.jaccard(a, b) >= 0.8


def test_manifest_hash_binds_approval(demo):
    b = _batch(demo)
    s = load(demo)
    assert not factory.approve_batch(demo, b["id"], "alex", "0" * 64, s)["ok"]
    # tamper with one cell's budget after drafting: approval must refuse
    demo.execute("update factory_cells set daily_budget=49 where cell_id=(select cell_id from factory_cells limit 1)")
    r = factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], s)
    assert not r["ok"] and "changed" in r["error"]
    demo.execute("update factory_cells set daily_budget=5 where daily_budget=49")
    assert factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], s)["ok"]
    assert not factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], s)["ok"]      # only once


def test_stale_network_limits_block_launch(demo):
    b = _batch(demo)
    demo.execute("update network_limits set verified_at='2026-01-01T00:00:00Z'")
    r = factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], load(demo))
    assert not r["ok"] and "verified" in r["error"]


def test_lifecycle_paused_verify_canary(demo):
    s = load(demo)
    b = _batch(demo)
    ad = DemoAdapter(demo)
    assert factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], s)["ok"]
    assert factory.advance(demo, ad, b["id"], "alex", b["manifest_hash"], s)["ok"] is False     # not verified yet
    _drain(demo, jobs.Runner(demo, jobs.default_executors(ad), s))
    created = rows(demo, "select status from campaigns where id like 'fx-%'")
    assert created and all(c["status"] == "paused" for c in created)                     # created paused
    assert one(demo, "select count(*) n from campaign_map where source='factory'")["n"] == len(created)
    assert factory.verify_batch(demo, ad, b["id"])["ok"]
    r1 = factory.advance(demo, ad, b["id"], "alex", b["manifest_hash"], s)
    assert r1["ok"] and r1["share"] == 0.05 and r1["released"] == max(5, -(-b["cells"] * 5 // 100))
    _drain(demo, jobs.Runner(demo, jobs.default_executors(ad), s))
    assert one(demo, "select count(*) n from campaigns where id like 'fx-%' and status='active'")["n"] == r1["released"]
    assert "wait" in factory.advance(demo, ad, b["id"], "alex", b["manifest_hash"], s)["error"]       # 24 h between stages
    clock.freeze(clock.now() + dt.timedelta(hours=25))
    r2 = factory.advance(demo, ad, b["id"], "alex", b["manifest_hash"], s)
    assert r2["ok"] and r2["share"] == 0.25


def test_canary_halts_on_disapprovals(demo):
    s = load(demo)
    b = _batch(demo)
    ad = DemoAdapter(demo)
    factory.approve_batch(demo, b["id"], "alex", b["manifest_hash"], s)
    _drain(demo, jobs.Runner(demo, jobs.default_executors(ad), s))
    factory.verify_batch(demo, ad, b["id"])
    demo.execute("update campaigns set status='disapproved' where id in (select id from campaigns where id like 'fx-%' limit 5)")
    r = factory.advance(demo, ad, b["id"], "alex", b["manifest_hash"], s)
    assert not r["ok"] and "disapproved" in r["error"]
    assert one(demo, "select state from batches where id=?", (b["id"],))["state"] == "halted"


def test_learning_phase_blocks_performance_budget_edits(demo):
    from moodison import safety
    demo.execute("insert into factory_cells(cell_id, network, campaign_id, state, live_at, fingerprint) values"
                 "('cX','google','go-A01','live',?, 'fpX')", (clock.iso(clock.now() - dt.timedelta(days=2)),))
    ad = DemoAdapter(demo)
    p = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="t", params={"daily_budget": 9.0})
    assert "learning" in p.get("blocked", "")
    p2 = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="cap", params={"daily_budget": 2.0},
                        kind="safety", check_id="exposure-guard")
    assert "blocked" not in p2                                # safety cuts still run


# ---------------------------------------------------------------- jobs
def test_jobs_priority_and_idempotency(con):
    order = []
    ex = {k: (lambda kk: lambda c, j, p: order.append(kk) or {"ok": True})(k) for k in jobs.PRIORITY}
    for kind in ("create", "read", "cut", "verify", "stop"):
        jobs.enqueue(con, kind, "google", "a1", {}, f"k-{kind}")
    assert jobs.enqueue(con, "stop", "google", "a1", {}, "k-stop") == one(con, "select id from jobs where idem_key='k-stop'")["id"]
    assert one(con, "select count(*) n from jobs")["n"] == 5
    s = load(con)
    con.execute("insert into network_limits(network, qps) values('google', 100)")
    jobs.Runner(con, ex, s).run_once()
    assert order == ["stop", "verify", "cut", "read", "create"]


def test_jobs_lanes_keep_stops_moving(con):
    s = load(con)
    con.execute("insert into network_limits(network, qps) values('meta', 1)")
    for i in range(50):
        jobs.enqueue(con, "create", "meta", "a1", {}, f"c{i}")
    jobs.enqueue(con, "stop", "meta", "a1", {}, "stop-1")
    ran = []
    r = jobs.Runner(con, {"create": lambda c, j, p: ran.append("create"), "stop": lambda c, j, p: ran.append("stop")}, s)
    r.run_once()
    assert ran[0] == "stop" and ran.count("create") <= 2      # the launch lane is rate limited


def test_jobs_retry_backoff_and_failure(con):
    s = load(con)
    con.execute("insert into network_limits(network, qps) values('google', 100)")
    jobs.enqueue(con, "read", "google", "a1", {}, "r1")
    calls = []

    def flaky(c, j, p):
        calls.append(1)
        raise jobs.RetryAfter(30)

    r = jobs.Runner(con, {"read": flaky}, s)
    r.run_once()
    j = one(con, "select * from jobs where idem_key='r1'")
    assert j["state"] == "queued" and clock.parse(j["not_before"]) >= clock.now() + dt.timedelta(seconds=29)
    r.run_once()
    assert len(calls) == 1                                    # respected Retry-After
    for _ in range(s["jobs"]["max_attempts"] + 2):
        clock.freeze(clock.now() + dt.timedelta(minutes=10))
        r.run_once()
    assert one(con, "select state from jobs where idem_key='r1'")["state"] == "failed"


def test_jobs_lease_reclaim(con):
    s = load(con)
    jobs.enqueue(con, "read", "google", "a1", {}, "r2")
    con.execute("update jobs set state='running', lease_until=? where idem_key='r2'", (clock.iso(clock.now() - dt.timedelta(seconds=1)),))
    assert jobs.Runner(con, {"read": lambda c, j, p: {}}, s).reclaim() == 1


# ---------------------------------------------------------------- roll-ups
def _many_findings(con, n=200):
    """n cells over 4 packages x 5 countries; findings concentrated on package ca5 in meta."""
    for i in range(n):
        pkg = f"ca{i % 4 + 3}"
        cc = ["US", "CA", "MX", "BR", "AR"][i % 5]
        net = "meta" if (i // 4) % 2 else "google"
        cell = f"R{i:04d}"
        con.execute("insert into cells(cell, play, country, pack, cpa_cap, daily_cap, network, angle) values(?,?,?,?,?,?,?,?)",
                    (cell, "p", cc, pkg, 10, 20, net, f"a{i % 3}"))
        con.execute("insert into campaigns(id, platform, name, cell, status, daily_budget) values(?,?,?,?,?,?)",
                    (f"x-{cell}", net, cell, cell, "active", 5.0))
        hit = (pkg == "ca5" and net == "meta") or i % 37 == 0
        if hit:
            con.execute("insert into findings(key, check_id, severity, campaign_id, cell, title, data, status) values(?,?,?,?,?,?,?, 'open')",
                        (f"cpc-drift|x-{cell}", "cpc-drift", "warning", f"x-{cell}", cell, f"CPC up in {cell}",
                         json.dumps({"spend": 10.0})))
    con.execute("insert into findings(key, check_id, severity, title, data, status) values('exposure-guard|W1','exposure-guard',"
                "'critical','Window at 96%','{}','open')")


def test_rollup_turns_many_findings_into_few_cards(con):
    _many_findings(con)
    n = one(con, "select count(*) n from findings where status='open'")["n"]
    r = rollup.build(con)
    assert len(r["cards"]) <= 10
    keys = [k for c in r["cards"] for k in c["keys"]] + [u["key"] for u in r["unclustered"]]
    assert len(keys) + r["overflow"]["findings"] == n
    assert len(keys) == len(set(keys))                        # each finding in exactly one place
    assert r["cards"][0]["check"] == "exposure-guard"         # cap-critical card first, on its own
    assert r["cards"][0]["findings"] == 1
    scopes = [c["scope"] for c in r["cards"]]
    assert any("package=ca5" in sc and "network=meta" in sc for sc in scopes)


def test_group_approval_needs_matching_hash(demo):
    from moodison import safety
    ad = DemoAdapter(demo)
    demo.execute("insert into findings(key, check_id, severity, campaign_id, cell, title, data, status) values"
                 "('cpc-drift|go-A01','cpc-drift','warning','go-A01','A01','x','{}','open')")
    p = safety.propose(demo, ad, action="pause", campaign_id="go-A01", reason="t", finding_key="cpc-drift|go-A01")
    r = rollup.build(demo, {"min_cells": 1})
    g = next(c for c in r["cards"] if p["id"] in c["proposals"])
    assert not rollup.approve_group(demo, g["id"], "alex", "nope", ad)["ok"]
    # a child changes after the person read the card: the old hash no longer works
    demo.execute("update proposals set after='{\"status\": \"paused\", \"x\": 1}' where id=?", (p["id"],))
    assert not rollup.approve_group(demo, g["id"], "alex", g["manifest_hash"], ad)["ok"]
    r = rollup.build(demo, {"min_cells": 1})
    g = next(c for c in r["cards"] if p["id"] in c["proposals"])
    out = rollup.approve_group(demo, g["id"], "alex", g["manifest_hash"], ad)
    assert out["ok"] and out["results"].get("applied") == 1
