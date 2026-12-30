"""Regression tests for the bugs found in the third audit (docs/audit-round-3.md). One test per fix."""
import numpy as np
import pytest

from moodison import cellalloc, clock, contracts, portfolio, safety, stats, sweep
from moodison.adapters.demo import DemoAdapter
from moodison.checks import REGISTRY
from moodison.checks.base import Ctx
from moodison.checks.money import sibling_cut
from moodison.config import DEFAULTS, load, save
from moodison.db import one, rows
from moodison.ledger import OrderEvent, record


def ctx_of(con):
    return Ctx(con, load(con))


def D0():
    return clock.today("Europe/Lisbon")


# 1. inactive cells (all campaigns paused) get no kill or scale, and no allocator money
def test_paused_cell_is_inactive_and_unfunded(demo):
    demo.execute("update campaigns set status='paused' where cell in ('A01', 'A03')")
    ctx = ctx_of(demo)
    a = portfolio.analyse(ctx)
    assert a["cells"]["A01"]["decision"] == "inactive"
    assert a["cells"]["A03"]["decision"] == "inactive"
    assert a["fit"]["actionable"] == a["fit"]["cells"] - 2
    p = cellalloc.plan(ctx, 60.0)
    assert all(c["cell"] not in ("A01", "A03") for c in p["cells"])
    assert {"A01", "A03"} <= {s["cell"] for s in p["skipped"]}


def test_retiring_cell_is_not_actionable(demo):
    demo.execute("update cells set state='retiring' where cell='A03'")
    assert "A03" not in portfolio.actionable_cells(ctx_of(demo))


# 2. FDR accounting: only executed decisions count, live cells stay in the history, money stops are separate
def test_past_counts_executed_only_and_keeps_live_cells(demo):
    t = D0()
    y = clock.add_days(t, -1)
    demo.execute("insert into portfolio_decisions(date, cell, family, error) values(?, 'A01', 'kill', 0.04)", (y,))
    demo.execute("insert into portfolio_decisions(date, cell, family, error) values(?, 'A02', 'kill', 0.03)", (y,))
    assert portfolio._past(demo, "kill", t, 28) == (0.0, 0)              # nothing carried out yet
    portfolio.mark_executed(demo, "A01", ("kill",), 7)
    s, n = portfolio._past(demo, "kill", t, 28)
    assert n == 1 and s == pytest.approx(0.04)                             # A01 is still a live cell: it counts
    demo.execute("insert into portfolio_decisions(date, cell, family, error, executed_at) values(?, 'A05', 'money_stop', 0.5, 'x')", (y,))
    assert portfolio._past(demo, "kill", t, 28)[1] == 1                    # money stops never use the kill budget
    assert portfolio.FAMILY["budget_exhausted"] == "money_stop"


def test_record_does_not_mark_executed(demo):
    sweep.sweep(demo)
    assert one(demo, "select count(*) n from portfolio_decisions where executed_at is not null")["n"] == 0


def test_approved_kill_is_charged_once(demo):
    ctx = ctx_of(demo)
    assert ctx.decide("A03")["decision"] == "kill"
    portfolio.record(demo, ctx)
    ad = DemoAdapter(demo)
    p = safety.propose(demo, ad, action="pause", campaign_id="me-A03", reason="kill", check_id="bayes-kill")
    safety.approve(demo, p["id"], "alex", ad)
    r = rows(demo, "select * from portfolio_decisions where cell='A03' and executed_at is not null")
    assert len(r) == 1 and r[0]["proposal_id"] == p["id"]


# 3. waterfill when the budget cannot cover every floor: a feasible prefix, never above B
@pytest.mark.parametrize("B", [0.0, 4.99, 5.0, 12.0, 23.0])
def test_waterfill_below_sum_of_floors(B):
    w = np.array([3.0, 2.0, 1.0, 0.5])
    L = np.full(4, 5.0)
    U = np.full(4, 20.0)
    x = cellalloc.waterfill(w, L, U, B)
    assert x.sum() <= B + 1e-9
    assert np.all((x == 0) | (x >= L - 1e-9))
    assert (x > 0).sum() == int(B // 5)
    cellalloc.check_invariants(x, L, U, B)


def test_invariants_raise_on_violation():
    with pytest.raises(cellalloc.AllocationError):
        cellalloc.check_invariants(np.array([6.0, 6.0]), np.full(2, 5.0), np.full(2, 10.0), 10.0)
    with pytest.raises(cellalloc.AllocationError):
        cellalloc.check_invariants(np.array([3.0]), np.full(1, 5.0), np.full(1, 10.0), 10.0)


def test_allocate_tight_budget_with_groups():
    n = 30
    rng = np.random.default_rng(4)
    shape, rate = rng.uniform(1, 5, n), rng.uniform(1, 5, n)
    L, U = np.full(n, 5.0), np.full(n, 30.0)
    groups = {"g": (np.arange(0, n, 2), 12.0)}
    r = cellalloc.allocate(shape, rate, np.full(n, 25.0), np.full(n, 10.0), L, U, 33.0, exposure=rng.uniform(0, 4, n), groups=groups)
    cellalloc.check_invariants(r["x"], L, U, 33.0, groups)


# 4. exploration never takes more than its reserve, and every thin funded cell is reported as exploring
def test_exploration_capped_at_reserve():
    n = 40
    shape, rate = np.full(n, 1.0), np.full(n, 0.5)            # wide priors, decent mean: all thin, all tempting
    L, U = np.full(n, 5.0), np.full(n, 20.0)
    B = 200.0
    r = cellalloc.allocate(shape, rate, np.full(n, 30.0), np.full(n, 10.0), L, U, B, exposure=np.zeros(n), explore_share=0.10)
    assert r["explore_spend"] <= 0.10 * B + 1e-9
    assert r["explore_spend"] == pytest.approx(r["x"][r["explore"]].sum())
    late = (r["x"] > 0) & ~r["admitted"]                 # thin cells funded outside the main budget
    assert np.all(r["explore"][late])


# 5. scale needs the matured decayed basis and positive cash over the last 28 days
def test_recent_cash_guard_blocks_scale(demo):
    assert ctx_of(demo).decide("A01")["decision"] == "scale"
    old = clock.add_days(D0(), -26)
    demo.execute("insert into daily_metrics(date, campaign_id, platform, cell, spend, impressions, clicks) values(?,?,?,?,?,?,?)",
                 (old, "go-A01", "google", "A01", 150.0, 3000, 300))
    d = ctx_of(demo).decide("A01")
    assert d["recent_cash"] < 0 < d["profit_decayed"]
    assert d["decision"] != "scale"


# 6. the pooled fit uses matured sales: spend from the last day (not matured) does not lift the prior
def test_fit_uses_matured_sales_only(demo):
    ctx = ctx_of(demo)
    f = portfolio.frame(ctx)
    assert np.all(f["k"] <= f["k_all"] + 1e-9)
    assert np.all(f["sales_mat"] <= f["sales"] + 1e-9)
    # every sale on the newest (unmatured) day is left out of k
    assert f["k"].sum() < f["k_all"].sum() or f["sales_mat"].sum() == f["sales"].sum()


# 7. holdouts are re-drawn every epoch and capped in tenure; their cost is reported
def test_holdout_epoch_salting_and_tenure(demo):
    cells = [f"C{i:03d}" for i in range(400)]
    a = {c for c in cells if portfolio.in_holdout(c, 0.1, "2026-12-01", 14)}
    b = {c for c in cells if portfolio.in_holdout(c, 0.1, "2027-01-15", 14)}
    assert a and b and a != b                                   # a new epoch, a new draw
    assert {c for c in cells if portfolio.in_holdout(c, 0.1, "2026-12-01", 14)} == a   # stable within an epoch
    t = D0()
    for i in range(1, 15):
        demo.execute("insert into portfolio_decisions(date, cell, family, error) values(?, 'A03', 'holdout', 0.01)", (clock.add_days(t, -i),))
    assert portfolio.holdout_tenure(demo, "A03", t, 14) == 14
    assert "holdout_cost" in portfolio.analyse(ctx_of(demo))["fit"]


def test_expected_false_kills_counts_executed_kills_only(demo):
    a = portfolio.analyse(ctx_of(demo))
    kills = [d for d in a["cells"].values() if d["decision"] == "kill"]
    assert a["fit"]["expected_false_kills"] == pytest.approx(sum(d["kill_error"] for d in kills), abs=1e-3)


# 8. zero or negative contribution cells are skipped, never given 1.5x the cap as a value
def test_zero_contribution_cell_skipped(demo):
    demo.execute("insert into cells(cell, play, country, pack, sku, cpa_cap, daily_cap, total_cap, window) values"
                 "('Z1','new','US','zz','NOSKU',10,20,200,'W1')")
    demo.execute("insert into campaigns values('go-Z1','google','nimbus-google','NR_Z1','Z1','active',5,'daily','USD','')")
    demo.execute("insert into daily_metrics(date, campaign_id, platform, cell, spend, clicks) values(?,?,?,?,?,?)",
                 (clock.add_days(D0(), -4), "go-Z1", "google", "Z1", 3.0, 5))
    demo.execute("insert into sku_costs values('NOSKU', 10.0, 9.9, 'Z pack')")       # contribution before ads < 0
    ctx = ctx_of(demo)
    full = portfolio.analyse(ctx)
    full["cells"]["Z1"]["contribution_per_sale"] = 0.0
    ctx._cache["portfolio_full"] = full
    p = cellalloc.plan(ctx, 60.0)
    assert all(c["cell"] != "Z1" or c["recommended"] == 0 for c in p["cells"])


# 9. sibling_cut leaves room for reservations
def test_sibling_cut_respects_reserved():
    members = {"a": {"daily_budget": 10.0, "spent": 2.0, "lag": 0.0, "possible": 18.0, "od": 2.0}}
    free = sibling_cut({"cap": 20.0, "spent": 2.0, "lag": 0.0}, members, 1.0)
    held = sibling_cut({"cap": 20.0, "spent": 2.0, "lag": 0.0, "reserved": 8.0}, members, 1.0)
    def budget(c):
        x = c.get("a", {})
        return 0.0 if x.get("action") == "pause" else x.get("daily_budget", 10.0)
    assert budget(held) < budget(free)


# 10. decayed counts are not exact Poisson: rho = sum(w^2)/sum(w) < 1 widens the posterior
def test_rho_inflates_variance(demo):
    a = portfolio.analyse(ctx_of(demo))
    for d in a["cells"].values():
        assert 0 < d["rho"] <= 1.0 + 1e-9
    d = a["cells"]["A01"]
    kappa = a["fit"]["kappa"]
    assert d["shape"] == pytest.approx(kappa + d["rho"] * d["decayed_sales"], rel=0.02)


# 11. one writer of target budgets: bayes-scale is evidence only
def test_bayes_scale_never_proposes(demo):
    fs = REGISTRY["bayes-scale"].fn(ctx_of(demo))
    assert fs and all(f.propose is None for f in fs)
    assert REGISTRY["bayes-scale"].action == "alert"
    assert all("loss_contract" in f.data for f in fs)


# 12. refund spike: one refund in five orders does not pause a cell
def test_refund_spike_one_in_five_is_quiet(con):
    from moodison import seed
    seed.seed(con)
    old = clock.iso(clock.now() - __import__("datetime").timedelta(days=8))
    for i in range(5):
        record(con, OrderEvent(order_id=f"R{i}", ts=old, sku="CA-4", gross=40.0, click_id=f"g{i}", click_ts=old,
                               utm_source="google", utm_medium="cpc", cell="A06"))
    record(con, OrderEvent(order_id="R0", event_type="refund", ref="r", ts=clock.iso(), amount=40.0))
    fs = [f for f in REGISTRY["refund-spike"].fn(ctx_of(con)) if f.cell == "A06"]
    assert not fs


def test_refund_spike_fires_on_many_refunds(con):
    from moodison import seed
    seed.seed(con)
    old = clock.iso(clock.now() - __import__("datetime").timedelta(days=9))
    for i in range(12):
        record(con, OrderEvent(order_id=f"F{i}", ts=old, sku="CA-4", gross=40.0, click_id=f"g{i}", click_ts=old,
                               utm_source="google", utm_medium="cpc", cell="A06"))
        if i < 8:
            record(con, OrderEvent(order_id=f"F{i}", event_type="refund", ref="r", ts=clock.iso(), amount=40.0))
    for i in range(30):                      # a healthy shop baseline elsewhere
        record(con, OrderEvent(order_id=f"H{i}", ts=old, sku="CA-4", gross=40.0, click_id=f"h{i}", click_ts=old,
                               utm_source="google", utm_medium="cpc", cell="A01"))
    fs = [f for f in REGISTRY["refund-spike"].fn(ctx_of(con)) if f.cell == "A06"]
    assert fs and fs[0].severity == "critical"


# 12c. a package that only this cell sells is compared with the shop-wide rate, not a Laplace 1/2
def test_refund_spike_single_package_uses_shop_rate(con):
    from moodison import seed
    seed.seed(con)
    old = clock.iso(clock.now() - __import__("datetime").timedelta(days=9))
    for i in range(30):
        record(con, OrderEvent(order_id=f"H{i}", ts=old, sku="CA-4", gross=40.0, click_id=f"h{i}", click_ts=old,
                               utm_source="google", utm_medium="cpc", cell="A01"))
    for i in range(10):
        record(con, OrderEvent(order_id=f"F{i}", ts=old, sku="CA-4", gross=40.0, click_id=f"g{i}", click_ts=old,
                               utm_source="google", utm_medium="cpc", cell="A06"))
        if i < 7:
            record(con, OrderEvent(order_id=f"F{i}", event_type="refund", ref="r", ts=clock.iso(), amount=40.0))
    fs = [f for f in REGISTRY["refund-spike"].fn(ctx_of(con)) if f.cell == "A06"]
    assert fs and fs[0].data["package_rate"] < 0.2


# 13. a collision order without a hold row is "absent", not held
def test_collision_without_hold_is_absent(demo):
    demo.execute("delete from commission_holds")
    fs = REGISTRY["partner-code-collision"].fn(ctx_of(demo))
    assert not fs


# 14. an unreachable kill line is None, not a sentinel number
def test_unreachable_kill_line_is_none():
    x = portfolio._spend_to_kill(np.array([500.0]), np.array([10.0]), 0.10)
    assert np.isnan(x[0])


def test_wait_cell_with_unreachable_kill_has_none(demo, monkeypatch):
    monkeypatch.setattr(portfolio, "_spend_to_kill", lambda shape, rate, e, cap_units_max=50.0: np.full(len(shape), np.nan))
    a = portfolio.analyse(ctx_of(demo))
    waits = [d for d in a["cells"].values() if d["decision"] == "wait"]
    assert waits and all(d["dollars_to_next"] is None and "unresolvable" in d["reason"] for d in waits)
    assert all(d["kill_at_spend"] is None for d in waits)


# 15. one config source for the money stop
def test_financial_stop_single_source():
    assert "budget_exhausted_caps" not in DEFAULTS["fdr"]
    assert DEFAULTS["bayes-kill"]["financial_stop_caps"] == 3.0
    a = stats.cpa_decision(0, 40.0, 40.0, 10.0)
    b = stats.cpa_decision(0, 40.0, 40.0, 10.0, financial_stop_caps=3.0)
    assert a["decision"] == b["decision"]


# 16. "4th line free" is an offer, not an off-brand search
def test_off_brand_does_not_flag_free_offers(demo):
    t = clock.add_days(D0(), -2)
    demo.execute("insert into search_terms values(?,?,?,?,?,?,?,?,?)", (t, "google", "go-A01", "canada esim 4th line free", 40, 400, 12.0, 0, "A01"))
    demo.execute("insert into search_terms values(?,?,?,?,?,?,?,?,?)", (t, "google", "go-A01", "free wifi toronto airport", 40, 400, 12.0, 0, "A01"))
    fs = REGISTRY["off-brand"].fn(ctx_of(demo))
    terms = [x for f in fs for x in f.data["terms"]]
    assert "free wifi toronto airport" in terms
    assert "canada esim 4th line free" not in terms
    assert "free" not in DEFAULTS["off-brand"]["words"]


# 17. found by the adversary: a money-loss pause is not blocked by a staged safety budget cut
def test_pause_supersedes_staged_safety_cut(demo):
    ad = DemoAdapter(demo)
    cut = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="cut", params={"daily_budget": 8.0}, kind="safety")
    assert cut["status"] == "staged"
    p = safety.propose(demo, ad, action="pause", campaign_id="go-A01", reason="loss", check_id="contribution-guard")
    assert p.get("status") == "staged"
    assert one(demo, "select status from proposals where id=?", (cut["id"],))["status"] == "superseded"


# 18. a loss contract is quoted on every scale card and opened when an allocator increase is carried out
def test_loss_contract_quote_and_open(demo):
    ctx = ctx_of(demo)
    d = ctx.decide("A01")
    q = contracts.quote(ctx, "A01", d, 11.0, 13.2)
    assert q["risk_r"] > 0 and "rollback" in q
    save(demo, {"safety": {"require_window": True}})
    ad = DemoAdapter(demo)
    p = safety.propose(demo, ad, action="set_budget", campaign_id="go-A01", reason="alloc", check_id="allocator",
                       params={"daily_budget": 12.0})
    if p.get("status") == "staged":
        safety.approve(demo, p["id"], "alex", ad)
        k = one(demo, "select * from loss_contracts where proposal_id=?", (p["id"],))
        assert k and k["old_budget"] == 11.0 and k["new_budget"] == 12.0 and k["status"] == "open"
