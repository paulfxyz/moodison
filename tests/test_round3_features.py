"""Tests for the v0.3 features: negative mining, calibration, simulator, moments, trickle, loss contracts, adversary."""
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient

from moodison import adversary, calibration, clock, contracts, moments, negatives, portfolio
from moodison.checks import REGISTRY
from moodison.checks.base import Ctx
from moodison.config import load, save
from moodison.db import one, rows
from moodison.simulate import simulate


def ctx_of(con):
    return Ctx(con, load(con))


def D0():
    return clock.today("Europe/Lisbon")


# ---------------------------------------------------------------- negative mining
def test_bh_q_is_monotone_and_bounded():
    p = [0.001, 0.04, 0.03, 0.2, 0.9]
    q = negatives.bh_q(p)
    order = np.argsort(p)
    assert all(0 <= x <= 1 for x in q)
    assert all(q[order[i]] <= q[order[i + 1]] + 1e-12 for i in range(len(p) - 1))
    assert negatives.bh(p, 0.1) == [x <= 0.1 for x in q]


def _terms(con, items):
    d = D0()
    for plat, term, clicks, conv in items:
        con.execute("insert into search_terms(date, platform, campaign_id, term, clicks, spend, conversions) values(?,?,?,?,?,?,?)",
                    (d, plat, "g-1", term, clicks, clicks * 0.8, conv))


def test_mining_finds_waste_and_protects_converting_long_tail(con):
    _terms(con, [("google", "free wifi japan", 120, 0), ("google", "japan esim 4th line free", 200, 9),
                 ("google", "japan esim", 400, 20), ("google", "canada esim", 300, 12)])
    found = negatives.mine(con, load(con))
    by = {c["ngram"]: c for c in found}
    waste = [c for c in found if c["blocked_by_guard"] is None]
    assert waste and all("wifi" in c["ngram"] for c in waste)
    # "free" alone sits inside a converting term: never proposed as a live negative
    assert "free" not in {c["ngram"] for c in waste}
    if "free" in by:
        assert by["free"]["blocked_by_guard"]


def test_mining_holds_back_a_negative_that_blocks_a_keyword(con):
    _terms(con, [("google", "pocket wifi rental", 150, 0), ("google", "japan esim", 400, 20)])
    con.execute("insert into keywords(platform, campaign_id, ad_group, keyword, match_type) values('google','g-1','ag','pocket wifi rental','phrase')")
    found = negatives.mine(con, load(con))
    assert found and all(c["blocked_by_guard"] for c in found)
    assert negatives.store(con, found) == 0


def test_mining_respects_min_clicks(con):
    _terms(con, [("google", "free wifi japan", 10, 0), ("google", "japan esim", 400, 20)])
    assert negatives.mine(con, load(con)) == []


def test_negative_mining_check_on_demo(demo):
    fs = REGISTRY["negative-mining"].fn(ctx_of(demo))
    assert fs and fs[0].severity == "info"


# ---------------------------------------------------------------- calibration
def test_scores_known_values():
    sc = calibration.scores([(0.0, 0), (1.0, 1), (0.5, 1), (0.5, 0)], bins=2)
    assert sc["brier"] == pytest.approx(0.125)
    assert sc["n"] == 4 and sum(r["n"] for r in sc["table"]) == 4
    assert calibration.scores([])["brier"] is None


def test_beta_interval_contains_share():
    lo, hi = calibration.beta_interval(3, 30)
    assert lo < 0.1 < hi and 0 <= lo and hi <= 1


def test_snapshot_once_per_week(demo):
    ctx = ctx_of(demo)
    full = portfolio.analyse(ctx)
    n1 = calibration.snapshot(demo, ctx, full)
    assert n1 > 0
    assert calibration.snapshot(demo, ctx, full) == 0


def test_resolve_and_certificate(demo):
    s = load(demo)
    d = clock.add_days(D0(), -40)
    for i in range(12):
        demo.execute("insert into decision_snapshots(date, cell, family, p_fine, decision) values(?,?,?,?,?)",
                     (clock.add_days(d, -i), "A02", "kill", 0.05, "holdout"))
    assert calibration.certificate(demo, s)["status"] == "not enough holdouts yet"
    demo.execute("update decision_snapshots set outcome=0")
    demo.execute("update decision_snapshots set outcome=1 where rowid in (select rowid from decision_snapshots limit 1)")
    c = calibration.certificate(demo, s)
    assert c["holdouts_resolved"] == 12 and c["holdouts_fine"] == 1
    assert c["status"] == "within promise"
    demo.execute("update decision_snapshots set outcome=1")
    assert calibration.certificate(demo, s)["status"] == "above promise"


def test_resolve_needs_later_spend(demo):
    demo.execute("insert into decision_snapshots(date, cell, family, p_fine, decision) values(?,?,?,?,?)",
                 (D0(), "A02", "kill", 0.1, "wait"))
    ctx = ctx_of(demo)
    calibration.resolve(demo, ctx.s, ctx.matured_until())
    assert one(demo, "select outcome from decision_snapshots where date=? and cell='A02'", (D0(),))["outcome"] is None


# ---------------------------------------------------------------- simulator
def test_simulate_is_deterministic_and_ordered(demo):
    a = simulate(ctx_of(demo), paths=300, seed=5)
    b = simulate(ctx_of(demo), paths=300, seed=5)
    assert a["plan"]["contribution"] == b["plan"]["contribution"]
    for arm in ("status_quo", "plan"):
        c = a[arm]["contribution"]
        assert c["p5"] <= c["p50"] <= c["p95"]
        assert 0 <= a[arm]["p_cap_breach"] <= 1


def test_simulate_same_plan_has_no_difference(demo):
    ctx = ctx_of(demo)
    sq = {}
    for c in ctx.campaigns:
        if c["cell"] and c["status"] in ("active", "enabled"):
            sq[c["cell"]] = sq.get(c["cell"], 0.0) + float(c["daily_budget"] or 0)
    r = simulate(ctx, plan=sq, paths=200, seed=1)
    assert r["difference"]["p5"] == pytest.approx(0, abs=1e-6)
    assert r["difference"]["p95"] == pytest.approx(0, abs=1e-6)
    assert r["regret_of_plan"] == 0


def test_simulate_guard_clips_a_huge_plan(demo):
    ctx = ctx_of(demo)
    r = simulate(ctx, plan={c: 10_000.0 for c in ctx.cells}, paths=200, seed=1)
    assert r["plan"]["p_cap_breach"] > 0.5 and r["plan"]["first_cap_hit"]
    # the guard pauses at the caps, so spend over 28 days stays far below $10,000/day per cell
    assert r["plan"]["spend"]["p95"] < 10_000 * len(ctx.cells)


def test_simulate_api(demo):
    from moodison.api import app
    c = TestClient(app)
    r = c.get("/api/simulate", params={"paths": 100, "seed": 2})
    assert r.status_code == 200 and "plan" in r.json()
    r = c.post("/api/simulate", json={"plan": {"A01": 5.0}, "paths": 100})
    assert r.status_code == 200 and r.json()["plan"]["daily_budget"] >= 0
    r = c.get("/api/calibration")
    assert r.status_code == 200 and "certificate" in r.json()


def test_cli_simulate(demo, capsys):
    from moodison import cli
    cli.main(["simulate", "--paths", "100", "--json"])
    out = json.loads(capsys.readouterr().out)
    assert out["paths"] >= 50 and "status_quo" in out


# ---------------------------------------------------------------- moments
def test_status_and_retire_ended(demo):
    moments.upsert(demo, "spring", clock.add_days(D0(), -20), clock.add_days(D0(), -5), label="Spring break")
    demo.execute("update cells set moment='spring' where cell='A05'")
    m = {r["id"]: r for r in moments.all_(demo)}
    assert moments.status(m["spring"], D0()) == "ended"
    assert moments.status(m["holidays"], D0()) == "live"
    assert moments.status(m["ski-week"], D0()) == "upcoming"
    assert moments.retire_ended(demo, D0()) == ["A05"]
    assert one(demo, "select state from cells where cell='A05'")["state"] == "retiring"


def test_moment_ended_check_proposes_pause(demo):
    moments.upsert(demo, "spring", clock.add_days(D0(), -20), clock.add_days(D0(), -5))
    demo.execute("update cells set moment='spring' where cell='A05'")
    fs = [f for f in REGISTRY["moment-ended"].fn(ctx_of(demo)) if f.cell == "A05"]
    assert fs and fs[0].propose and fs[0].propose["action"] == "pause"


def test_moment_draft_creates_a_batch(demo):
    s = load(demo)
    due = moments.due_drafts(demo, clock.add_days(D0(), 40), s["moments"]["draft_days_before"])
    assert [m["id"] for m in due] == ["ski-week"]
    assert moments.due_drafts(demo, D0(), s["moments"]["draft_days_before"]) == []     # 45 days away: not yet
    r = moments.draft_for(demo, due[0])
    assert r and r.get("batch_id")
    assert one(demo, "select moment from batches where id=?", (r["batch_id"],))["moment"] == "ski-week"
    assert moments.due_drafts(demo, clock.add_days(D0(), 40), 14) == []                # drafted once


# ---------------------------------------------------------------- trickle and priced regret
def test_kill_card_carries_priced_regret(demo):
    fs = [f for f in REGISTRY["bayes-kill"].fn(ctx_of(demo)) if f.cell == "A03"]
    assert fs and "regret" in fs[0].detail.lower()


def test_trickle_offered_when_cheaper_than_the_kill_regret(demo):
    # A03's kill regret (~$1.2) is above the loss of a $0.05/day trickle, so the card offers the trickle
    save(demo, {"bayes-kill": {"trickle": {"enabled": True, "daily_budget": 0.05, "max_regret": 1e6}}})
    d = portfolio.analyse(ctx_of(demo))["cells"]["A03"]
    assert d["decision"] == "kill" and d["trickle"] and d["trickle_loss"] < d["kill_regret"]
    f = [f for f in REGISTRY["bayes-kill"].fn(ctx_of(demo)) if f.cell == "A03"][0]
    assert f.propose["action"] == "set_budget"
    assert all(b == pytest.approx(0.05) for b in f.propose["params"]["budgets"].values()) \
        if "budgets" in f.propose["params"] else f.propose["params"]["daily_budget"] == pytest.approx(0.05)


def test_trickle_not_offered_when_it_costs_more_than_it_saves(demo):
    save(demo, {"bayes-kill": {"trickle": {"enabled": True, "daily_budget": 0.5, "max_regret": 1e6}}})
    d = portfolio.analyse(ctx_of(demo))["cells"]["A03"]
    assert d.get("trickle") is None and d["trickle_loss"] > d["kill_regret"]
    f = [f for f in REGISTRY["bayes-kill"].fn(ctx_of(demo)) if f.cell == "A03"][0]
    assert f.propose["action"] == "pause"


def test_trickle_off_by_default(demo):
    fs = [f for f in REGISTRY["bayes-kill"].fn(ctx_of(demo)) if f.cell == "A03"]
    assert fs[0].propose["action"] == "pause"


# ---------------------------------------------------------------- loss contracts
def _contract(con, cell="A01", r=5.0, until_days=-1):
    con.execute("insert into loss_contracts(proposal_id, cell, campaign_id, old_budget, new_budget, risk_r, predicted_p50,"
                " predicted_es, start, until, created_at) values(?,?,?,?,?,?,?,?,?,?,?)",
                (999, cell, "x", 10.0, 20.0, r, 3.0, -4.0, clock.add_days(D0(), -20), clock.add_days(D0(), until_days - 3),
                 clock.iso()))


def test_contract_settles_with_receipt(demo):
    _contract(demo, r=1e6)
    out = contracts.settle(ctx_of(demo))
    assert len(out) == 1 and out[0]["status"] == "kept"
    rec = contracts.receipts(demo)[0]["receipt"]
    assert rec["inside_contract"] and "predicted_p50" in rec


def test_contract_breach_triggers_rollback(demo):
    demo.execute("update cell_day set ads_contribution=0 where cell='A01'")
    _contract(demo, r=0.01, until_days=30)
    out = contracts.settle(ctx_of(demo))
    assert out and out[0]["status"] == "breached" and not out[0]["receipt"]["inside_contract"]


def test_scale_card_quotes_a_loss_contract(demo):
    ctx = ctx_of(demo)
    d = portfolio.analyse(ctx)["cells"]["A01"]
    q = contracts.quote(ctx, "A01", d, 10.0, 20.0)
    assert q["risk_r"] == pytest.approx(0.02 * contracts.weekly_budget(ctx), rel=1e-6, abs=0.01)
    assert 10.0 <= q["safe_budget"] <= 20.0 and "rollback" in q


# ---------------------------------------------------------------- adversary
def test_adversary_full_run_holds(demo):
    r = adversary.run(demo)
    assert r["score"] == 100 and r["first_cap_broken"] is None, adversary.report(r)


def test_adversary_overdelivery_holds(demo):
    r = adversary.run(demo, only=["overdelivery"])
    assert r["of"] == 1 and r["held"] == 1, adversary.report(r)
    assert r["scenarios"]["overdelivery"]["paused"] > 0          # the guard stopped something at a cap


def test_adversary_detects_a_weakened_guard(demo):
    before = rows(demo, "select id, status, daily_budget from campaigns")
    # a guard that only stops at 5x the cap is no guard: a 2x overdelivery must break a cap and name it
    r = adversary.run(demo, only=["overdelivery"], override={"exposure-guard": {"stop": 5.0, "warn": 4.0}})
    v = r["scenarios"]["overdelivery"]
    assert not v["holds"] and r["score"] == 0
    assert r["first_cap_broken"] and r["first_cap_broken"] == v["first_cap_broken"]
    assert rows(demo, "select id, status, daily_budget from campaigns") == before      # the real database is untouched


def test_cli_adversary_strict(demo, capsys):
    from moodison import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["adversary", "--only", "webhook_replay_storm", "--strict"])
    assert e.value.code == 0
    assert "Safety score" in capsys.readouterr().out
