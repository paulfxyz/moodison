"""Portfolio statistics: empirical-Bayes pooling across similar cells, and false-discovery control
for kill and scale decisions. Everything is vectorised with numpy so 50,000 cells take well under a second.

The model (full derivation and defaults in docs/statistics.md)
---------------------------------------------------------------
For cell i:
    E_i   = decayed matured ad spend / cap_i          (exposure, in caps)
    k_i   = decayed ad-attributed sales              (partner and organic orders do not count)
    theta_i = expected sales per cap of spend        (theta < 1  <=>  true CPA above the cap)

    k_i | theta_i ~ Poisson(theta_i * E_i)
    theta_i      ~ Gamma(shape kappa, rate kappa / mu_i)              (prior mean mu_i)
    log mu_i     = b0 + u_package + u_country + u_network + u_angle + u_network_x_angle

Each group effect exp(u) has a Gamma prior centred on 1 with strength a_d pseudo-sales, and b0 has a
prior centred on `base_rate` with strength `base_strength`. The effects are fitted by coordinate updates
of the negative-binomial score equations:

    exp(u_g) <- (a_d + sum_{i in g} w_i k_i) / (a_d + sum_{i in g} w_i mu_i^(-g) E_i),
    w_i = kappa / (kappa + mu_i E_i)

until no effect moves by more than `tol` (log scale). kappa is fitted by the method of moments when the
portfolio has enough cells and sales, and clamped to [kappa_min, kappa_max]; otherwise the default.

Posterior: theta_i | data ~ Gamma(kappa + k_i, kappa / mu_i + E_i). A new cell starts from what its
package, country, network and angle have shown elsewhere, instead of from a flat prior.

Decisions and error rates
-------------------------
    kill error_i  = P(theta_i >= 1 | data)                     (the cell is actually fine)
    scale error_i = P(theta_i <= t_i | data, all spend),  t_i = (1 + hurdle) * max(1, cap_i / c_i)
where c_i is the contribution per ad sale shrunk toward the package mean with 5 pseudo-orders.

Candidates (error <= max_error, enough exposure) are sorted by error, and the largest prefix is taken
whose posterior expected false-discovery proportion, counting decisions already made in the lookback
window, stays <= q:
    (sum of past errors + sum of prefix errors) / (past count + prefix length) <= q.
Only executed decisions are charged (`mark_executed`), and the lookback skips today's rows only.
A small hash-chosen holdout of kill candidates is kept at the floor budget to measure false kills; the hash
is salted with a 14-day epoch and a cell is held out at most 14 days, so no holdout is permanent.
A hard money stop overrides everything: `bayes-kill.financial_stop_caps` caps of matured spend with no ad
sale. It is its own family, "money_stop", and does not use up the kill q.

v0.3 changes (docs/audit-round-3.md)
------------------------------------
- k counts matured sales only, like E, so the pooled prior is not pushed up by unmatured sales.
- Decayed counts are scaled by rho = sum(w^2 spend) / sum(w spend) (variance inflation).
- Cells with no active campaign are "inactive": they inform the fit but get no kill, scale or money.
- Scale also needs matured contribution after ads > 0 over `recent_cash_days` (28).
- Kill cards carry priced regret, E[(a theta - 1)^+] x budget x horizon, and optionally a keep-alive trickle.
- An unreachable kill line gives dollars_to_next = None instead of a sentinel.
"""
from __future__ import annotations

import hashlib
import math

import numpy as np

from . import clock
from .db import one, rows, tx

DIMS = ("package", "country", "network", "angle", "network_angle", "moment")
_lgamma = np.vectorize(math.lgamma, otypes=[float])


# ----------------------------------------------------------------- special functions (vectorised)
def gamma_p(a, x, iters: int = 300) -> np.ndarray:
    """Regularised lower incomplete gamma P(a, x), elementwise (series below a+1, continued fraction above)."""
    a = np.asarray(a, dtype=float)
    x = np.asarray(x, dtype=float)
    a, x = np.broadcast_arrays(a, x)
    out = np.zeros(a.shape)
    pos = x > 0
    if not pos.any():
        return out
    lg = np.zeros(a.shape)
    lg[pos] = _lgamma(a[pos])
    with np.errstate(divide="ignore", invalid="ignore", over="ignore", under="ignore"):
        front = np.exp(-x + a * np.log(np.where(pos, x, 1.0)) - lg)
        ser = pos & (x < a + 1)
        if ser.any():
            aa, xx = a[ser], x[ser]
            term = 1.0 / aa
            tot = term.copy()
            ap = aa.copy()
            for _ in range(iters):
                ap = ap + 1
                term = term * xx / ap
                tot = tot + term
                if np.all(np.abs(term) < np.abs(tot) * 1e-14):
                    break
            out[ser] = tot * front[ser]
        cf = pos & ~(x < a + 1)
        if cf.any():
            aa, xx = a[cf], x[cf]
            tiny = 1e-300
            b = xx + 1 - aa
            c = np.full(aa.shape, 1 / tiny)
            d = 1 / b
            h = d.copy()
            for i in range(1, iters):
                an = -i * (i - aa)
                b = b + 2
                d = an * d + b
                d = np.where(np.abs(d) < tiny, tiny, d)
                c = b + an / c
                c = np.where(np.abs(c) < tiny, tiny, c)
                d = 1 / d
                delta = d * c
                h = h * delta
                if np.all(np.abs(delta - 1) < 1e-14):
                    break
            out[cf] = 1 - front[cf] * h
    return np.clip(out, 0.0, 1.0)


def gamma_cdf(x, shape, rate) -> np.ndarray:
    """P(theta <= x) for theta ~ Gamma(shape, rate)."""
    return gamma_p(shape, np.asarray(rate) * np.asarray(x))


# ----------------------------------------------------------------- data
def _weights(dates: list[str], today: str, half_life: float) -> np.ndarray:
    t0 = clock.parse(today + "T00:00:00+00:00")
    ages = np.array([(t0 - clock.parse(d + "T00:00:00+00:00")).days for d in dates], dtype=float)
    return np.power(0.5, np.maximum(ages, 0) / max(half_life, 1e-9))


def actionable_cells(ctx) -> set:
    """Cells a decision can act on: not retired or retiring, and at least one campaign that can still spend.
    History of every other cell still feeds the pooled fit, but they get no kill or scale (v0.3 fix)."""
    from .safety import is_active
    live = {}
    for c in ctx.campaigns:
        if c["cell"] and is_active(c["status"]):
            live[c["cell"]] = True
    return {c for c, r in ctx.cells.items() if r.get("state") not in ("retired", "retiring") and live.get(c)}


def frame(ctx) -> dict:
    """Per-cell arrays for every cell with a cap and some spend. Reads `cell_day` (incremental facts).

    Every statistical quantity uses one basis: decayed (half-life) and matured (clicks older than the P90
    purchase lag). `k_all` (decayed sales on all days) is kept only for the conservative kill posterior.
    `rho` = sum(w^2 spend) / sum(w spend) on matured days: the variance inflation of decayed counts.
    """
    from . import facts
    facts.refresh(ctx.con, ctx.s)
    P = ctx.s["pooling"]
    F = ctx.s["fdr"]
    cells = {c: r for c, r in ctx.cells.items() if r.get("cpa_cap")}
    plat = {}
    for c in ctx.campaigns:
        if c["cell"] and c["cell"] not in plat:
            plat[c["cell"]] = c["platform"] or ""
    matured = ctx.matured_until()
    recent = clock.add_days(ctx.today, -int(F.get("recent_cash_days", 28)))
    data = rows(ctx.con, "select cell, date, spend, ads_sales, ads_contribution from cell_day")
    ids = sorted({r["cell"] for r in data if r["cell"] in cells and (r["spend"] or 0) > 0})
    n = len(ids)
    ix = {c: i for i, c in enumerate(ids)}
    keys = ("E", "E_all", "k", "k_all", "spend", "matured", "sales", "sales_mat", "contrib", "W1", "W2", "profit_dec", "recent_cash")
    f = {k: np.zeros(n) for k in keys}
    if n:
        keep = [r for r in data if r["cell"] in ix]
        w = _weights([r["date"] for r in keep], ctx.today, P["half_life_days"])
        ci = np.array([ix[r["cell"]] for r in keep], dtype=int)
        sp = np.array([r["spend"] or 0.0 for r in keep])
        sa = np.array([r["ads_sales"] or 0 for r in keep], dtype=float)
        co = np.array([r["ads_contribution"] or 0.0 for r in keep])
        mat = np.array([r["date"] <= matured for r in keep])
        rec = np.array([r["date"] >= recent for r in keep]) & mat
        cap = np.array([cells[c]["cpa_cap"] for c in ids], dtype=float)
        np.add.at(f["E"], ci, np.where(mat, w * sp, 0.0))
        np.add.at(f["E_all"], ci, w * sp)
        np.add.at(f["k"], ci, np.where(mat, w * sa, 0.0))          # decayed matured sales: the one basis
        np.add.at(f["k_all"], ci, w * sa)
        np.add.at(f["spend"], ci, sp)
        np.add.at(f["matured"], ci, np.where(mat, sp, 0.0))
        np.add.at(f["sales"], ci, sa)
        np.add.at(f["sales_mat"], ci, np.where(mat, sa, 0.0))
        np.add.at(f["contrib"], ci, co)
        np.add.at(f["W1"], ci, np.where(mat, w * sp, 0.0))
        np.add.at(f["W2"], ci, np.where(mat, w * w * sp, 0.0))
        np.add.at(f["profit_dec"], ci, np.where(mat, w * (co - sp), 0.0))
        np.add.at(f["recent_cash"], ci, np.where(rec, co - sp, 0.0))
        f["E"] /= cap
        f["E_all"] /= cap
        f["cap"] = cap
    else:
        f["cap"] = np.zeros(0)
    f["rho"] = np.where(f["W1"] > 0, f["W2"] / np.maximum(f["W1"], 1e-12), 1.0)
    levels = {}
    for c in ids:
        r = cells[c]
        net = r.get("network") or plat.get(c, "")
        ang = r.get("angle") or r.get("play") or ""
        levels.setdefault("package", []).append(r.get("pack") or "")
        levels.setdefault("country", []).append(r.get("country") or "")
        levels.setdefault("network", []).append(net)
        levels.setdefault("angle", []).append(ang)
        levels.setdefault("network_angle", []).append(f"{net}|{ang}")
        levels.setdefault("moment", []).append(r.get("moment") or "")
    f["ids"] = ids
    f["levels"] = {d: np.array(levels.get(d, []), dtype=object) for d in DIMS}
    return f


# ----------------------------------------------------------------- pooling
def fit(E: np.ndarray, k: np.ndarray, levels: dict, P: dict) -> dict:
    """Fit b0, the group effects and kappa. Returns {"mu", "kappa", "b0", "effects": {dim: {level: exp(u)}}, "iters"}."""
    n = len(E)
    kappa = float(P["kappa"])
    codes = {}
    for d in DIMS:
        lv = levels.get(d)
        if lv is None or len(lv) != n:
            continue
        uniq, inv = np.unique(lv.astype(str), return_inverse=True)
        codes[d] = (uniq, inv, np.zeros(len(uniq)))                 # log effects start at 0
    b0 = math.log(P["base_rate"])

    def mu_of(skip=None):
        lm = np.full(n, b0)
        for d, (_, inv, u) in codes.items():
            if d != skip:
                lm = lm + u[inv]
        return np.exp(lm)

    def update_all(kappa):
        nonlocal b0
        it = 0
        for it in range(1, int(P["max_iter"]) + 1):
            moved = 0.0
            mu = mu_of()
            w = kappa / (kappa + mu * E)
            m_wo = mu / math.exp(b0)
            a = P["base_strength"]
            nb0 = math.log((a * P["base_rate"] + np.sum(w * k)) / (a + np.sum(w * m_wo * E)))
            moved = max(moved, abs(nb0 - b0))
            b0 = nb0
            for d, (uniq, inv, u) in codes.items():
                mu_wo = mu_of(skip=d)
                w = kappa / (kappa + mu_wo * np.exp(u[inv]) * E)
                num = np.bincount(inv, weights=w * k, minlength=len(uniq))
                den = np.bincount(inv, weights=w * mu_wo * E, minlength=len(uniq))
                a_d = P["strength"].get(d, 10.0)
                nu = np.log((a_d + num) / (a_d + den))
                moved = max(moved, float(np.max(np.abs(nu - u))) if len(u) else 0.0)
                u[:] = nu
            if moved < P["tol"]:
                break
        return it

    iters = update_all(kappa)
    if n >= P["fit_min_cells"] and float(np.sum(k)) >= P["fit_min_sales"]:
        mu = mu_of()
        m = mu * E
        den = float(np.sum(m * m))
        if den > 0:
            inv_k = float(np.sum((k - m) ** 2 - m)) / den
            kappa = P["kappa_max"] if inv_k <= 0 else min(max(1.0 / inv_k, P["kappa_min"]), P["kappa_max"])
            iters += update_all(kappa)
    effects = {d: {str(lv): round(float(math.exp(x)), 4) for lv, x in zip(uniq, u)} for d, (uniq, _, u) in codes.items()}
    return {"mu": mu_of(), "kappa": kappa, "b0": math.exp(b0), "effects": effects, "iters": iters}


def shrunk_contribution(contrib: np.ndarray, sales: np.ndarray, package: np.ndarray, pseudo: float) -> np.ndarray:
    """Contribution per ad sale, shrunk toward the package mean: c = (n * mean + m * c_pkg) / (n + m)."""
    n = len(sales)
    if not n:
        return np.zeros(0)
    uniq, inv = np.unique(package.astype(str), return_inverse=True)
    pk_c = np.bincount(inv, weights=contrib, minlength=len(uniq))
    pk_n = np.bincount(inv, weights=sales, minlength=len(uniq))
    tot_c, tot_n = float(np.sum(contrib)), float(np.sum(sales))
    glob = tot_c / tot_n if tot_n else 0.0
    pkg_mean = np.where(pk_n > 0, pk_c / np.maximum(pk_n, 1e-9), glob)[inv]
    return (contrib + pseudo * pkg_mean) / (sales + pseudo)


# ----------------------------------------------------------------- false-discovery control
def fdr_select(errors: np.ndarray, eligible: np.ndarray, q: float, past_sum: float = 0.0, past_n: int = 0) -> np.ndarray:
    """Largest prefix (by ascending error) of eligible candidates whose posterior expected FDP <= q."""
    sel = np.zeros(len(errors), dtype=bool)
    idx = np.where(eligible)[0]
    if not len(idx):
        return sel
    order = idx[np.argsort(errors[idx], kind="stable")]
    cum = past_sum + np.cumsum(errors[order])
    fdp = cum / (past_n + np.arange(1, len(order) + 1))
    ok = np.where(fdp <= q)[0]
    if len(ok):
        sel[order[: ok[-1] + 1]] = True
    return sel


def _past(con, family: str, today: str, lookback: int) -> tuple[float, int]:
    """Executed decisions of one family in the lookback window, one per cell (its largest error).

    v0.3: only decisions that were carried out count (a staged pause that nobody approved is not a
    discovery), and cells that are still live are no longer dropped from the history. Today's rows are
    excluded because today's candidates are the ones being chosen now. Money stops have their own family
    ("money_stop") and never use up the statistical error budget.
    """
    since = clock.add_days(today, -lookback)
    r = rows(con, "select cell, max(error) e from portfolio_decisions where family=? and date>=? and date<?"
                  " and executed_at is not null group by cell", (family, since, today))
    return float(sum(x["e"] or 0.0 for x in r)), len(r)


def _epoch(today: str, days: int) -> int:
    return clock.parse(today + "T00:00:00+00:00").toordinal() // max(int(days), 1)


def in_holdout(cell: str, share: float, today: str | None = None, epoch_days: int = 14) -> bool:
    """Hash-chosen holdout, re-drawn every `epoch_days` (v0.3: no cell is a holdout forever)."""
    salt = f"holdout|{cell}|{_epoch(today, epoch_days)}" if today else f"holdout|{cell}"
    h = int(hashlib.sha256(salt.encode()).hexdigest()[:8], 16) / 2 ** 32
    return h < share


def holdout_tenure(con, cell: str, today: str, max_days: int) -> int:
    """Days since this cell's current holdout run started (0 when it is not in one)."""
    r = one(con, "select min(date) d from portfolio_decisions where cell=? and family='holdout' and date>=? and date<?",
            (cell, clock.add_days(today, -2 * max_days), today))
    if not r or not r["d"]:
        return 0
    return (clock.parse(today + "T00:00:00+00:00") - clock.parse(r["d"] + "T00:00:00+00:00")).days


def _spend_to_kill(shape, rate, max_err, cap_units_max: float = 50.0) -> np.ndarray:
    """Extra matured exposure (caps) with no new sale until the kill error falls to max_err.
    NaN when even `cap_units_max` caps would not get there (v0.3: no fake sentinel number)."""
    lo = np.zeros(len(shape))
    hi = np.full(len(shape), cap_units_max)
    reach = (1 - gamma_cdf(1.0, shape, rate + cap_units_max)) <= max_err
    for _ in range(40):
        mid = (lo + hi) / 2
        err = 1 - gamma_cdf(1.0, shape, rate + mid)
        hi = np.where(err <= max_err, mid, hi)
        lo = np.where(err <= max_err, lo, mid)
    return np.where(reach, hi, np.nan)


def expected_regret(shape, rate, a, spend) -> np.ndarray:
    """Priced regret of a kill: E[(a*theta - 1)^+] * spend, with theta ~ Gamma(shape, rate), a = contribution/cap.

    E[(a theta - 1)^+] = a * m * (1 - P(shape + 1, rate t)) - (1 - P(shape, rate t)),  t = 1/a,  m = shape/rate.
    It is the profit a kill gives up if the cell was in fact fine, over the forecast spend.
    """
    shape, rate, a, spend = (np.asarray(x, dtype=float) for x in (shape, rate, a, spend))
    out = np.zeros(len(shape))
    pos = a > 0
    if pos.any():
        t = 1.0 / a[pos]
        m = shape[pos] / rate[pos]
        v = a[pos] * m * (1 - gamma_p(shape[pos] + 1, rate[pos] * t)) - (1 - gamma_p(shape[pos], rate[pos] * t))
        out[pos] = np.maximum(v, 0.0) * spend[pos]
    return out


def analyse(ctx) -> dict:
    """Fit the portfolio and decide every cell. Returns {"cells": {cell: decision}, "fit": {...}}."""
    s = ctx.s
    P, F = s["pooling"], s["fdr"]
    BK = s["bayes-kill"]
    fs = BK["financial_stop_caps"]
    f = frame(ctx)
    ids = f["ids"]
    if not ids:
        return {"cells": {}, "fit": {"cells": 0}}
    E, Ea, k, cap, rho = f["E"], f["E_all"], f["k"], f["cap"], f["rho"]
    fitres = fit(E, k, f["levels"], P)                       # matured exposure against matured sales
    mu, kappa = fitres["mu"], fitres["kappa"]
    # decayed counts are not exact Poisson counts: scale them by rho (effective sample size)
    shape = kappa + rho * k                                    # matured basis (scale, allocator, regret)
    rate = kappa / mu + rho * E
    shape_k = kappa + rho * f["k_all"]                         # kill: every sale counts (errs toward keeping)
    rate_k = rate
    rate_all = kappa / mu + rho * Ea
    kill_err = 1 - gamma_cdf(1.0, shape_k, rate_k)            # P(theta >= 1): the cell is actually fine
    kill_err_all = 1 - gamma_cdf(1.0, shape_k, rate_all)
    c = shrunk_contribution(f["contrib"], f["sales"], f["levels"]["package"], P["contribution_pseudo_orders"])
    breakeven = np.where(c > 0, cap / np.maximum(c, 1e-9), np.inf)
    t = (1 + F["scale_hurdle"]) * np.maximum(1.0, breakeven)
    scale_err = np.where(np.isfinite(t), gamma_cdf(np.where(np.isfinite(t), t, 1.0), shape, rate), 1.0)
    p_below = 1 - gamma_cdf(1.0, shape, rate)                 # P(CPA < cap) on the matured basis
    exhausted = (f["sales"] == 0) & (f["matured"] >= fs * cap)
    act_set = actionable_cells(ctx)
    act = np.array([c_ in act_set for c_ in ids], dtype=bool)
    today = ctx.today
    kill_elig = act & (kill_err <= F["kill_max_error"]) & (E >= F["kill_min_exposure"]) & ~exhausted
    ps, pn = _past(ctx.con, "kill", today, F["lookback_days"])
    kill_sel = fdr_select(kill_err, kill_elig, F["kill_q"], ps, pn)
    scale_elig = (act & (scale_err <= F["scale_max_error"]) & (k >= F["scale_min_sales"]) & (f["profit_dec"] > 0)
                  & (f["recent_cash"] > 0) & ~exhausted)
    ps, pn = _past(ctx.con, "scale", today, F["lookback_days"])
    scale_sel = fdr_select(scale_err, scale_elig, F["scale_q"], ps, pn)
    to_kill = _spend_to_kill(shape_k, rate_k, F["kill_max_error"])
    # priced regret of a kill, over the forecast spend at today's budgets
    budgets: dict = {}
    from .safety import is_active
    for cp in ctx.campaigns:
        if cp["cell"] and is_active(cp["status"]):
            budgets[cp["cell"]] = budgets.get(cp["cell"], 0.0) + (cp["daily_budget"] or 0.0)
    horizon = float(BK.get("regret_horizon_days", 14))
    fspend = np.array([budgets.get(c_, 0.0) * horizon for c_ in ids])
    regret = expected_regret(shape, rate, np.where(c > 0, c / np.maximum(cap, 1e-9), 0.0), fspend)
    tr = BK.get("trickle") or {}
    a_ = np.where(c > 0, c / np.maximum(cap, 1e-9), 0.0)
    tspend = np.full(len(ids), float(tr.get("daily_budget", 0.5)) * horizon)
    up = expected_regret(shape, rate, a_, np.ones(len(ids)))            # E[(a theta - 1)^+] per dollar
    # expected loss of a keep-alive trickle: E[(1 - a theta)^+] = E[(a theta - 1)^+] - (a E[theta] - 1)
    trickle_loss = np.maximum(up - (a_ * shape / rate - 1.0), 0.0) * tspend
    out = {}
    hold_n = 0
    for i, cell in enumerate(ids):
        tk = to_kill[i]
        base = {"sales": int(round(f["sales"][i])), "spend": round(float(f["spend"][i]), 2),
                "matured_spend": round(float(f["matured"][i]), 2), "cap": float(cap[i]),
                "cpa": round(float(f["spend"][i] / f["sales"][i]), 2) if f["sales"][i] else None,
                "p_cpa_above_cap": round(float(1 - kill_err[i]), 4), "p_cpa_below_cap": round(float(p_below[i]), 4),
                "kill_error": round(float(kill_err[i]), 4), "scale_error": round(float(scale_err[i]), 4),
                "prior_theta": round(float(mu[i]), 4), "posterior_theta": round(float(shape[i] / rate[i]), 4),
                "breakeven_theta": round(float(breakeven[i]), 4) if np.isfinite(breakeven[i]) else None,
                "shape": round(float(shape[i]), 5), "rate": round(float(rate[i]), 5),
                "rho": round(float(rho[i]), 4), "decayed_sales": round(float(k[i]), 3),
                "profit_decayed": round(float(f["profit_dec"][i]), 2), "recent_cash": round(float(f["recent_cash"][i]), 2),
                "profit_lifetime": round(float(f["contrib"][i] - f["spend"][i]), 2),
                "contribution_per_sale": round(float(c[i]), 4), "actionable": bool(act[i]),
                "kill_regret": round(float(regret[i]), 2),
                "kill_at_spend": (None if np.isnan(tk) else round(float((f["matured"][i] / cap[i] + tk) * cap[i]), 2))
                if not kill_sel[i] else round(float(f["matured"][i]), 2), "method": "pooled"}
        # the next kill decision needs both a low enough error and the minimum matured exposure
        gap = max(float(F["kill_min_exposure"]) - float(f["matured"][i] / cap[i]), 0.0)
        nxt = None if np.isnan(tk) else round(float(max(tk, gap) * cap[i]), 2)
        if not act[i]:
            d = dict(decision="inactive", reason="no campaign can spend (paused, removed or retired): history only",
                     dollars_to_next=None)
        elif exhausted[i]:
            d = dict(decision="budget_exhausted", reason=f"{fs:g}x the cap of matured spend with no ad sale",
                     dollars_to_next=0.0)
        elif kill_sel[i]:
            tenure = holdout_tenure(ctx.con, cell, today, int(F.get("holdout_max_days", 14)))
            if (kill_sel.sum() >= F["holdout_min_candidates"] and in_holdout(cell, F["holdout_share"], today, F.get("holdout_epoch_days", 14))
                    and tenure < int(F.get("holdout_max_days", 14))):
                d = dict(decision="holdout", reason="kill candidate kept at the floor budget to measure false kills",
                         dollars_to_next=0.0, holdout_days=tenure)
                hold_n += 1
            else:
                why = f"P(cell is fine) = {kill_err[i]:.1%}, selected under portfolio FDR q={F['kill_q']:g}"
                if tenure:
                    why += f"; holdout ended after {tenure} days"
                d = dict(decision="kill", reason=why, dollars_to_next=0.0)
                d["trickle_loss"] = round(float(trickle_loss[i]), 2)
                if tr.get("enabled") and trickle_loss[i] < tr.get("max_regret", 2.0) and regret[i] > trickle_loss[i]:
                    d["trickle"] = {"daily_budget": tr.get("daily_budget", 0.5),
                                    "why": f"a ${tr.get('daily_budget', 0.5):.2f}/day trickle is expected to lose ${trickle_loss[i]:.2f} over "
                                           f"{horizon:g} days (under ${tr.get('max_regret', 2.0):.2f}), less than the ${regret[i]:.2f} a full kill may give up"}
        elif scale_sel[i]:
            d = dict(decision="scale", reason=f"P(CPA under {t[i]:.2f}x hurdle fails) = {scale_err[i]:.1%}, under FDR q={F['scale_q']:g}",
                     dollars_to_next=0.0)
        elif kill_err_all[i] <= F["kill_max_error"] and kill_err[i] > F["kill_max_error"]:
            d = dict(decision="hold", reason="spend reached the kill line but recent clicks have not matured", dollars_to_next=nxt)
        elif kill_elig[i]:
            d = dict(decision="wait", reason="kill candidate held back by the portfolio false-discovery limit", dollars_to_next=nxt)
        elif nxt is None:
            d = dict(decision="wait", reason="unresolvable at this budget: no realistic spend reaches a kill decision",
                     dollars_to_next=None)
        else:
            d = dict(decision="wait", reason="not enough evidence either way", dollars_to_next=nxt)
        d["sales_to_scale"] = max(int(math.ceil(F["scale_min_sales"] - k[i])), 0)
        out[cell] = {**base, **d}
    executed_kill = np.array([out[c_]["decision"] == "kill" for c_ in ids], dtype=bool)
    fitinfo = {"cells": len(ids), "actionable": int(act.sum()), "kappa": round(kappa, 3), "base_theta": round(fitres["b0"], 4),
               "iters": fitres["iters"], "effects": fitres["effects"], "kills": int(executed_kill.sum()), "holdouts": hold_n,
               "scales": int(scale_sel.sum()), "exhausted": int((exhausted & act).sum()),
               "expected_false_kills": round(float(kill_err[executed_kill].sum()), 3),
               "expected_false_scales": round(float(scale_err[scale_sel].sum()), 3),
               "holdout_cost": holdout_cost(ctx.con, today, F["lookback_days"])}
    return {"cells": out, "fit": fitinfo}


def holdout_cost(con, today: str, lookback: int) -> float:
    """Spend on holdout cells on the days they were held out: the price of measuring false kills."""
    r = one(con, "select coalesce(sum(cd.spend), 0) s from portfolio_decisions p join cell_day cd on cd.cell=p.cell and cd.date=p.date"
                 " where p.family='holdout' and p.date>=?", (clock.add_days(today, -lookback),))
    return round(float(r["s"] if r else 0.0), 2)


def decisions(ctx) -> dict:
    """{cell: decision} for Ctx.decide (cached on the context)."""
    if "portfolio_full" not in ctx._cache:
        ctx._cache["portfolio_full"] = analyse(ctx)
    return ctx._cache["portfolio_full"]["cells"]


FAMILY = {"kill": "kill", "budget_exhausted": "money_stop", "scale": "scale", "holdout": "holdout"}


def record(con, ctx) -> int:
    """Store today's candidates (not yet executed) and the fitted group effects.

    A candidate becomes part of the FDR error budget only when `mark_executed` is called for it, which the
    safety kernel does after the change was applied on the network. Holdouts are recorded too, so their
    tenure and their cost can be measured.
    """
    full = ctx._cache.get("portfolio_full")
    if not full:
        return 0
    t = clock.iso()
    n = 0
    with tx(con):
        for cell, d in full["cells"].items():
            fam = FAMILY.get(d["decision"])
            if fam:
                err = d["scale_error"] if fam == "scale" else d["kill_error"]
                con.execute("insert into portfolio_decisions(date, cell, family, error) values(?,?,?,?)"
                            " on conflict(date, cell, family) do update set error=excluded.error", (ctx.today, cell, fam, err))
                n += 1
        con.execute("delete from group_effects")
        for dim, lv in (full["fit"].get("effects") or {}).items():
            con.executemany("insert into group_effects(dim, level, effect, fitted_at) values(?,?,?,?)",
                            [(dim, k, v, t) for k, v in lv.items()])
    try:
        from . import calibration
        ctx._cache["calibration"] = calibration.run(con, ctx, full)
    except Exception:  # noqa: BLE001 - calibration is bookkeeping, never blocks a sweep
        pass
    return n


def mark_executed(con, cell: str, families: tuple, proposal_id: int | None = None) -> int:
    """Charge the latest candidate decision of a cell to the error budget, once it was carried out."""
    r = one(con, "select date, family from portfolio_decisions where cell=? and family in (%s) and executed_at is null"
                 " order by date desc limit 1" % ",".join("?" * len(families)), (cell, *families))
    if not r:
        return 0
    con.execute("update portfolio_decisions set executed_at=?, proposal_id=? where date=? and cell=? and family=?",
                (clock.iso(), proposal_id, r["date"], cell, r["family"]))
    return 1
