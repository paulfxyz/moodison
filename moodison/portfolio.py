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
A small hash-chosen holdout of kill candidates is kept at the floor budget to measure false kills.
A hard money stop overrides everything: `budget_exhausted_caps` caps of matured spend with no ad sale.
"""
from __future__ import annotations

import hashlib
import math

import numpy as np

from . import clock
from .db import rows, tx

DIMS = ("package", "country", "network", "angle", "network_angle")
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


def frame(ctx) -> dict:
    """Per-cell arrays for every cell with a cap and some spend. Reads `cell_day` (incremental facts)."""
    from . import facts
    facts.refresh(ctx.con, ctx.s)
    P = ctx.s["pooling"]
    cells = {c: r for c, r in ctx.cells.items() if r.get("cpa_cap")}
    plat = {}
    for c in ctx.campaigns:
        if c["cell"] and c["cell"] not in plat:
            plat[c["cell"]] = c["platform"] or ""
    matured = ctx.matured_until()
    data = rows(ctx.con, "select cell, date, spend, ads_sales, ads_contribution from cell_day")
    ids = sorted({r["cell"] for r in data if r["cell"] in cells and (r["spend"] or 0) > 0})
    n = len(ids)
    ix = {c: i for i, c in enumerate(ids)}
    f = {k: np.zeros(n) for k in ("E", "E_all", "k", "spend", "matured", "sales", "contrib")}
    if n:
        keep = [r for r in data if r["cell"] in ix]
        w = _weights([r["date"] for r in keep], ctx.today, P["half_life_days"])
        ci = np.array([ix[r["cell"]] for r in keep], dtype=int)
        sp = np.array([r["spend"] or 0.0 for r in keep])
        sa = np.array([r["ads_sales"] or 0 for r in keep], dtype=float)
        co = np.array([r["ads_contribution"] or 0.0 for r in keep])
        mat = np.array([r["date"] <= matured for r in keep])
        cap = np.array([cells[c]["cpa_cap"] for c in ids], dtype=float)
        np.add.at(f["E"], ci, np.where(mat, w * sp, 0.0))
        np.add.at(f["E_all"], ci, w * sp)
        np.add.at(f["k"], ci, w * sa)
        np.add.at(f["spend"], ci, sp)
        np.add.at(f["matured"], ci, np.where(mat, sp, 0.0))
        np.add.at(f["sales"], ci, sa)
        np.add.at(f["contrib"], ci, co)
        f["E"] /= cap
        f["E_all"] /= cap
        f["cap"] = cap
    else:
        f["cap"] = np.zeros(0)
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


def _past(con, family: str, today: str, lookback: int, exclude: set) -> tuple[float, int]:
    since = clock.add_days(today, -lookback)
    r = [x for x in rows(con, "select cell, max(error) e from portfolio_decisions where family=? and date>=? and date<?"
                              " group by cell", (family, since, today)) if x["cell"] not in exclude]
    return float(sum(x["e"] for x in r)), len(r)


def in_holdout(cell: str, share: float) -> bool:
    h = int(hashlib.sha256(f"holdout|{cell}".encode()).hexdigest()[:8], 16) / 2 ** 32
    return h < share


def _spend_to_kill(shape, rate, max_err, cap_units_max: float = 50.0) -> np.ndarray:
    """Extra matured exposure (caps) with no new sale until the kill error falls to max_err."""
    lo = np.zeros(len(shape))
    hi = np.full(len(shape), cap_units_max)
    for _ in range(40):
        mid = (lo + hi) / 2
        err = 1 - gamma_cdf(1.0, shape, rate + mid)
        hi = np.where(err <= max_err, mid, hi)
        lo = np.where(err <= max_err, lo, mid)
    return hi


def analyse(ctx) -> dict:
    """Fit the portfolio and decide every cell. Returns {"cells": {cell: decision}, "fit": {...}}."""
    s = ctx.s
    P, F = s["pooling"], s["fdr"]
    f = frame(ctx)
    ids = f["ids"]
    if not ids:
        return {"cells": {}, "fit": {"cells": 0}}
    E, Ea, k, cap = f["E"], f["E_all"], f["k"], f["cap"]
    fitres = fit(E, k, f["levels"], P)
    mu, kappa = fitres["mu"], fitres["kappa"]
    shape = kappa + k
    rate_m = kappa / mu + E
    rate_a = kappa / mu + Ea
    kill_err = 1 - gamma_cdf(1.0, shape, rate_m)               # P(theta >= 1): the cell is actually fine
    kill_err_all = 1 - gamma_cdf(1.0, shape, rate_a)
    c = shrunk_contribution(f["contrib"], f["sales"], f["levels"]["package"], P["contribution_pseudo_orders"])
    breakeven = np.where(c > 0, cap / np.maximum(c, 1e-9), np.inf)
    t = (1 + F["scale_hurdle"]) * np.maximum(1.0, breakeven)
    scale_err = np.where(np.isfinite(t), gamma_cdf(np.where(np.isfinite(t), t, 1.0), shape, rate_a), 1.0)
    p_below = 1 - gamma_cdf(1.0, shape, rate_a)                # P(CPA < cap) on all spend
    exhausted = (f["sales"] == 0) & (f["matured"] >= F["budget_exhausted_caps"] * cap)
    profit = f["contrib"] - f["spend"]
    today = ctx.today
    kill_elig = (kill_err <= F["kill_max_error"]) & (E >= F["kill_min_exposure"]) & ~exhausted
    ps, pn = _past(ctx.con, "kill", today, F["lookback_days"], set(ids))
    kill_sel = fdr_select(kill_err, kill_elig, F["kill_q"], ps, pn)
    scale_elig = (scale_err <= F["scale_max_error"]) & (f["sales"] >= F["scale_min_sales"]) & (profit > 0) & ~exhausted
    ps, pn = _past(ctx.con, "scale", today, F["lookback_days"], set(ids))
    scale_sel = fdr_select(scale_err, scale_elig, F["scale_q"], ps, pn)
    to_kill = _spend_to_kill(shape, rate_m, F["kill_max_error"])
    out = {}
    for i, cell in enumerate(ids):
        base = {"sales": int(round(f["sales"][i])), "spend": round(float(f["spend"][i]), 2),
                "matured_spend": round(float(f["matured"][i]), 2), "cap": float(cap[i]),
                "cpa": round(float(f["spend"][i] / f["sales"][i]), 2) if f["sales"][i] else None,
                "p_cpa_above_cap": round(float(1 - kill_err[i]), 4), "p_cpa_below_cap": round(float(p_below[i]), 4),
                "kill_error": round(float(kill_err[i]), 4), "scale_error": round(float(scale_err[i]), 4),
                "prior_theta": round(float(mu[i]), 4), "posterior_theta": round(float(shape[i] / rate_m[i]), 4),
                "breakeven_theta": round(float(breakeven[i]), 4) if np.isfinite(breakeven[i]) else None,
                "shape": round(float(shape[i]), 5), "rate": round(float(rate_a[i]), 5),
                "contribution_per_sale": round(float(c[i]), 4),
                "kill_at_spend": round(float((f["matured"][i] / cap[i] + to_kill[i]) * cap[i]), 2) if not kill_sel[i] else
                round(float(f["matured"][i]), 2), "method": "pooled"}
        if exhausted[i]:
            d = dict(decision="budget_exhausted", reason=f"{F['budget_exhausted_caps']:g}x the cap of matured spend with no ad sale",
                     dollars_to_next=0.0)
        elif kill_sel[i]:
            if kill_sel.sum() >= F["holdout_min_candidates"] and in_holdout(cell, F["holdout_share"]):
                d = dict(decision="holdout", reason="kill candidate kept at the floor budget to measure false kills",
                         dollars_to_next=0.0)
            else:
                d = dict(decision="kill", reason=f"P(cell is fine) = {kill_err[i]:.1%}, selected under portfolio FDR q={F['kill_q']:g}",
                         dollars_to_next=0.0)
        elif scale_sel[i]:
            d = dict(decision="scale", reason=f"P(CPA under {t[i]:.2f}x hurdle fails) = {scale_err[i]:.1%}, under FDR q={F['scale_q']:g}",
                     dollars_to_next=0.0)
        elif kill_err_all[i] <= F["kill_max_error"] and kill_err[i] > F["kill_max_error"]:
            d = dict(decision="hold", reason="spend reached the kill line but recent clicks have not matured",
                     dollars_to_next=round(float(to_kill[i] * cap[i]), 2))
        elif kill_elig[i]:
            d = dict(decision="wait", reason="kill candidate held back by the portfolio false-discovery limit",
                     dollars_to_next=round(float(to_kill[i] * cap[i]), 2))
        else:
            d = dict(decision="wait", reason="not enough evidence either way",
                     dollars_to_next=round(float(to_kill[i] * cap[i]), 2))
        d["sales_to_scale"] = max(int(F["scale_min_sales"] - f["sales"][i]), 0)
        out[cell] = {**base, **d}
    fitinfo = {"cells": len(ids), "kappa": round(kappa, 3), "base_theta": round(fitres["b0"], 4), "iters": fitres["iters"],
               "effects": fitres["effects"], "kills": int(kill_sel.sum()), "scales": int(scale_sel.sum()),
               "exhausted": int(exhausted.sum()),
               "expected_false_kills": round(float(kill_err[kill_sel].sum()), 3),
               "expected_false_scales": round(float(scale_err[scale_sel].sum()), 3)}
    return {"cells": out, "fit": fitinfo}


def decisions(ctx) -> dict:
    """{cell: decision} for Ctx.decide (cached on the context)."""
    if "portfolio_full" not in ctx._cache:
        ctx._cache["portfolio_full"] = analyse(ctx)
    return ctx._cache["portfolio_full"]["cells"]


def record(con, ctx) -> int:
    """Store today's kill/scale decisions (for the FDR error budget) and the fitted group effects."""
    full = ctx._cache.get("portfolio_full")
    if not full:
        return 0
    t = clock.iso()
    n = 0
    with tx(con):
        for cell, d in full["cells"].items():
            fam = {"kill": "kill", "budget_exhausted": "kill", "scale": "scale"}.get(d["decision"])
            if fam:
                err = d["kill_error"] if fam == "kill" else d["scale_error"]
                con.execute("insert or replace into portfolio_decisions values(?,?,?,?)", (ctx.today, cell, fam, err))
                n += 1
        con.execute("delete from group_effects")
        for dim, lv in (full["fit"].get("effects") or {}).items():
            con.executemany("insert into group_effects(dim, level, effect, fitted_at) values(?,?,?,?)",
                            [(dim, k, v, t) for k, v in lv.items()])
    return n
