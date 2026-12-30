"""Portfolio statistics and the cell allocator: pooling, FDR, Thompson allocation invariants."""
import numpy as np
import pytest

from moodison import cellalloc, portfolio, stats
from moodison.checks.base import Ctx
from moodison.config import DEFAULTS, load


def P():
    return DEFAULTS["pooling"]


def test_gamma_p_matches_scalar():
    a = np.array([0.5, 1, 2, 5, 12, 40, 150])
    x = np.array([0.3, 1, 4, 3, 15, 30, 160])
    vec = portfolio.gamma_p(a, x)
    for ai, xi, v in zip(a, x, vec):
        assert v == pytest.approx(stats.gamma_p(float(ai), float(xi)), abs=1e-7)


def _groups(n_per=40, seed=1):
    rng = np.random.default_rng(seed)
    E = np.r_[rng.uniform(2, 6, n_per), rng.uniform(2, 6, n_per)]
    k = np.r_[rng.poisson(1.6 * E[:n_per]), rng.poisson(0.3 * E[n_per:])].astype(float)
    pkg = np.array(["good"] * n_per + ["bad"] * n_per, dtype=object)
    return E, k, pkg


def test_pooling_new_cell_follows_its_group():
    E, k, pkg = _groups()
    # one brand-new cell in each group: no spend, no sales
    E = np.r_[E, 0.0, 0.0]
    k = np.r_[k, 0.0, 0.0]
    pkg = np.r_[pkg, np.array(["good", "bad"], dtype=object)]
    f = portfolio.fit(E, k, {"package": pkg}, P())
    mu = f["mu"]
    assert mu[-2] > 1.0 > mu[-1]                     # prior follows the group
    assert f["effects"]["package"]["good"] > f["effects"]["package"]["bad"]


def test_pooling_shrinks_toward_group_mean():
    E, k, pkg = _groups()
    f = portfolio.fit(E, k, {"package": pkg}, P())
    mu, kappa = f["mu"], f["kappa"]
    post = (kappa + k) / (kappa / mu + E)            # posterior mean of theta per cell
    raw = k / E
    lo, hi = np.minimum(raw, mu), np.maximum(raw, mu)
    assert np.all(post >= lo - 1e-9) and np.all(post <= hi + 1e-9)


def test_fdr_select_respects_q():
    rng = np.random.default_rng(3)
    err = rng.uniform(0, 0.4, 500)
    sel = portfolio.fdr_select(err, np.ones(500, dtype=bool), 0.05)
    assert sel.any()
    assert err[sel].mean() <= 0.05 + 1e-12
    # adding the next-best rejected candidate would break q
    nxt = np.sort(err[~sel])[0]
    assert (err[sel].sum() + nxt) / (sel.sum() + 1) > 0.05
    # past errors in the lookback count against the budget
    assert portfolio.fdr_select(err, np.ones(500, dtype=bool), 0.05, past_sum=5.0, past_n=10).sum() < sel.sum()
    assert not portfolio.fdr_select(err, np.zeros(500, dtype=bool), 0.05).any()


def test_budget_exhausted_hard_stop(demo):
    """A cell with no ad sale after bayes-kill.financial_stop_caps x its cap is stopped whatever the pooled prior says."""
    demo.execute("insert into cells(cell, play, country, pack, cpa_cap, daily_cap, window) values('Z9','burn','US','ca4',5,20,'W1')")
    demo.execute("insert into campaigns values('go-Z9','google','nimbus-google','NR_Z9 burn','Z9','active',10,'daily','USD','')")
    from moodison import clock
    d0 = clock.today("Europe/Lisbon")
    for i in range(1, 4):
        demo.execute("insert into daily_metrics values(?,?,?,?,?,?,?,?,?,?)",
                     (clock.add_days(d0, -i - 3), "google", "go-Z9", "Z9", 6.0, 400, 30, 0, 0, 0))
    ctx = Ctx(demo, load(demo))
    d = ctx.decide("Z9")
    assert d["decision"] in ("kill", "budget_exhausted")


# ---------------------------------------------------------------- allocator invariants
def _arrays(n, seed):
    rng = np.random.default_rng(seed)
    shape = rng.uniform(1, 20, n)
    rate = shape / rng.uniform(0.3, 2.5, n)
    contrib = rng.uniform(10, 40, n)
    cap = rng.uniform(8, 20, n)
    L = np.full(n, 5.0)
    U = rng.uniform(4, 50, n)                        # some U < L: infeasible, must get 0
    E = rng.uniform(0, 6, n)
    return shape, rate, contrib, cap, L, U, E


def _check(r, L, U, B, groups=None):
    x = r["x"]
    assert np.all(x <= U + 1e-9)
    assert np.all((x == 0) | (x >= L - 0.01))        # rounding down to cents may shave < 1 cent
    assert x.sum() <= B + 1e-6
    assert np.all(x[L > U + 1e-9] == 0)
    for idx, cap in (groups or {}).values():
        assert x[idx].sum() <= cap + 1e-6


@pytest.mark.parametrize("n,B", [(10, 40.0), (10, 10_000.0), (2_000, 9_000.0), (50_000, 400_000.0), (50_000, 2_000_000.0)])
def test_allocator_invariants(n, B):
    shape, rate, contrib, cap, L, U, E = _arrays(n, n)
    net = np.arange(n) % 4
    groups = {"g0": (np.where(net == 0)[0], B * 0.2), "g1": (np.where(net == 1)[0], B * 0.5)}
    r = cellalloc.allocate(shape, rate, contrib, cap, L, U, B, exposure=E, groups=groups, rng=np.random.default_rng(1))
    _check(r, L, U, B, groups)


def test_allocator_uses_budget_when_cells_are_good():
    n = 200
    shape = np.full(n, 50.0)
    rate = np.full(n, 25.0)                          # theta ~ 2 sales per cap unit: every cell is good
    contrib, cap = np.full(n, 30.0), np.full(n, 10.0)
    L, U = np.full(n, 5.0), np.full(n, 50.0)
    for B in (500.0, 4_000.0, 20_000.0):
        r = cellalloc.allocate(shape, rate, contrib, cap, L, U, B, exposure=np.full(n, 10.0))
        _check(r, L, U, B)
        assert r["x"].sum() == pytest.approx(min(B, U.sum()), abs=n * 0.011)


def test_allocator_does_not_fund_losers():
    n = 50
    shape = np.full(n, 200.0)
    rate = np.full(n, 1000.0)                        # theta ~ 0.2: every cell loses money
    r = cellalloc.allocate(shape, rate, np.full(n, 20.0), np.full(n, 10.0), np.full(n, 5.0), np.full(n, 50.0), 1000.0,
                           exposure=np.full(n, 20.0))
    assert r["x"].sum() == 0


def test_plan_on_demo(demo):
    ctx = Ctx(demo, load(demo))
    p = cellalloc.plan(ctx, 60.0)
    assert p["allocated"] <= 60.0
    for c in p["cells"]:
        assert c["recommended"] <= c["ceiling"] + 1e-9
        assert c["recommended"] == 0 or c["recommended"] >= c["floor"] - 0.01
    assert all(c["cell"] != "A03" for c in p["cells"] if c["recommended"] > 0)   # the killed cell gets nothing
