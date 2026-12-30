"""Small-sample statistics for acquisition decisions. Pure Python, no SciPy.

Models (see docs/statistics.md):
- Sales per dollar  lambda ~ Gamma(shape = a0 + k, rate = b0 + S), where k sales came from S dollars.
  The default prior is one sale per cap spent: a0 = 1, b0 = cap. True CPA = 1 / lambda.
- Conversion rate   p ~ Beta(a0 + s, b0 + n - s) for s purchases from n clicks.
- Two-proportion tests use the normal approximation, 5% two-sided and 80% power by default.
"""
from __future__ import annotations

import math
from statistics import NormalDist

_N = NormalDist()


# ----------------------------------------------------------------- special functions
def gamma_p(a: float, x: float) -> float:
    """Regularized lower incomplete gamma P(a, x) (Numerical Recipes: series or continued fraction)."""
    if x <= 0:
        return 0.0
    if a <= 0:
        raise ValueError("a must be > 0")
    gln = math.lgamma(a)
    if x < a + 1:
        ap, s, d = a, 1.0 / a, 1.0 / a
        for _ in range(1000):
            ap += 1
            d *= x / ap
            s += d
            if abs(d) < abs(s) * 1e-14:
                break
        return s * math.exp(-x + a * math.log(x) - gln)
    b = x + 1 - a
    c, d = 1e300, 1 / b
    h = d
    for i in range(1, 1000):
        an = -i * (i - a)
        b += 2
        d = an * d + b
        d = 1e-300 if abs(d) < 1e-300 else d
        c = b + an / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        h *= d * c
        if abs(d * c - 1) < 1e-14:
            break
    return 1 - math.exp(-x + a * math.log(x) - gln) * h


def _betacf(a: float, b: float, x: float) -> float:
    qab, qap, qam = a + b, a + 1, a - 1
    c, d = 1.0, 1 - qab * x / qap
    d = 1e-300 if abs(d) < 1e-300 else d
    d = 1 / d
    h = d
    for m in range(1, 1000):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1 + aa * d
        d = 1e-300 if abs(d) < 1e-300 else d
        c = 1 + aa / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1 + aa * d
        d = 1e-300 if abs(d) < 1e-300 else d
        c = 1 + aa / c
        c = 1e-300 if abs(c) < 1e-300 else c
        d = 1 / d
        de = d * c
        h *= de
        if abs(de - 1) < 1e-14:
            break
    return h


def beta_cdf(x: float, a: float, b: float) -> float:
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0:
        return 0.0
    if x >= 1:
        return 1.0
    lbt = math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b) + a * math.log(x) + b * math.log(1 - x)
    if x < (a + 1) / (a + b + 2):
        return math.exp(lbt) * _betacf(a, b, x) / a
    return 1 - math.exp(lbt) * _betacf(b, a, 1 - x) / b


# ----------------------------------------------------------------- CPA posterior
def p_cpa_above(k: int, spend: float, cap: float, prior_sales: float = 1.0, prior_spend: float | None = None) -> float:
    """P(true CPA > cap | k sales from `spend`). Equals P(lambda < 1/cap) under the Gamma posterior."""
    b0 = cap if prior_spend is None else prior_spend
    return gamma_p(prior_sales + k, (b0 + spend) / cap)


def p_cpa_below(k: int, spend: float, cap: float, **kw) -> float:
    return 1.0 - p_cpa_above(k, spend, cap, **kw)


def kill_multiple(k: int, p: float = 0.95, prior_sales: float = 1.0, prior_spend_caps: float = 1.0) -> float:
    """Smallest spend, in multiples of the cap, at which P(CPA > cap) >= p with k sales (bisection)."""
    lo, hi = 0.0, 200.0
    if p_cpa_above(k, hi, 1.0, prior_sales, prior_spend_caps) < p:
        return math.inf
    for _ in range(100):
        mid = (lo + hi) / 2
        if p_cpa_above(k, mid, 1.0, prior_sales, prior_spend_caps) >= p:
            hi = mid
        else:
            lo = mid
    return hi


def kill_table(p: float = 0.95, max_sales: int = 4, **kw) -> list[dict]:
    return [{"sales": k, "kill_at_caps": round(kill_multiple(k, p, **kw), 2)} for k in range(max_sales + 1)]


def p_zero_sales(spend: float, true_cpa: float) -> float:
    """Poisson chance of no sale after `spend` when the true CPA is `true_cpa` (false-kill risk)."""
    return math.exp(-spend / true_cpa)


def cpa_decision(k: int, matured_spend: float, total_spend: float, cap: float, *, kill_p=0.95, scale_p=0.90,
                 scale_min_sales=8, prior_sales=1.0, prior_spend_caps=1.0, financial_stop_caps=None) -> dict:
    """Kill / wait / scale for one cell, with the probability and the dollars needed for the next decision.

    Kill uses matured spend only (clicks old enough for their sales to have arrived) and every sale,
    which errs toward keeping a cell. Scale uses all spend, which errs toward not scaling.
    """
    if financial_stop_caps is None:      # one source of truth: settings bayes-kill.financial_stop_caps
        from .config import DEFAULTS
        financial_stop_caps = DEFAULTS["bayes-kill"]["financial_stop_caps"]
    kw = {"prior_sales": prior_sales, "prior_spend": prior_spend_caps * cap}
    p_above = p_cpa_above(k, matured_spend, cap, **kw)
    p_below_all = 1 - p_cpa_above(k, total_spend, cap, **kw)
    kill_at = kill_multiple(k, kill_p, prior_sales, prior_spend_caps) * cap
    out = {"sales": k, "matured_spend": round(matured_spend, 2), "spend": round(total_spend, 2), "cap": cap,
           "p_cpa_above_cap": round(p_above, 4), "p_cpa_below_cap": round(p_below_all, 4),
           "kill_at_spend": round(kill_at, 2), "cpa": round(total_spend / k, 2) if k else None}
    if p_above >= kill_p:
        out.update(decision="kill", reason=f"P(CPA > cap) = {p_above:.0%} with {k} sale(s)", dollars_to_next=0.0)
    elif k >= scale_min_sales and p_below_all >= scale_p:
        out.update(decision="scale", reason=f"P(CPA < cap) = {p_below_all:.0%} with {k} sales", dollars_to_next=0.0)
    else:
        need = max(kill_at - matured_spend, 0.0)
        if total_spend >= kill_at and matured_spend < kill_at:
            out.update(decision="hold", reason="spend reached the kill line but recent clicks have not matured")
        elif k == 0 and total_spend >= financial_stop_caps * cap:
            out.update(decision="wait", reason=f"financial stop, inconclusive: {financial_stop_caps:g}x cap with no sale")
        else:
            out.update(decision="wait", reason="not enough evidence either way")
        out["dollars_to_next"] = round(need, 2)
        out["sales_to_scale"] = max(scale_min_sales - k, 0)
    out["financial_stop"] = k == 0 and total_spend >= financial_stop_caps * cap
    return out


# ----------------------------------------------------------------- conversion rate
def beta_posterior(s: int, n: int, a0: float = 1.0, b0: float = 49.0) -> tuple[float, float]:
    """Beta posterior of CVR. Default prior = a 2% planning rate worth 50 clicks."""
    return a0 + s, b0 + max(n - s, 0)


def p_cvr_above(threshold: float, s: int, n: int, a0: float = 1.0, b0: float = 49.0) -> float:
    a, b = beta_posterior(s, n, a0, b0)
    return 1 - beta_cdf(threshold, a, b)


def cvr_interval(s: int, n: int, level: float = 0.9, a0: float = 1.0, b0: float = 49.0) -> tuple[float, float]:
    a, b = beta_posterior(s, n, a0, b0)
    return _beta_ppf((1 - level) / 2, a, b), _beta_ppf(1 - (1 - level) / 2, a, b)


def _beta_ppf(q: float, a: float, b: float) -> float:
    lo, hi = 0.0, 1.0
    for _ in range(80):
        mid = (lo + hi) / 2
        if beta_cdf(mid, a, b) < q:
            lo = mid
        else:
            hi = mid
    return (lo + hi) / 2


# ----------------------------------------------------------------- tests and economics
def sample_size(p1: float, p2: float, alpha: float = 0.05, power: float = 0.80) -> int:
    """Clicks per arm to detect p1 -> p2 with a two-sided two-proportion z-test."""
    if p1 == p2:
        return 10**9
    za, zb = _N.inv_cdf(1 - alpha / 2), _N.inv_cdf(power)
    pb = (p1 + p2) / 2
    n = (za * math.sqrt(2 * pb * (1 - pb)) + zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2 / (p1 - p2) ** 2
    return math.ceil(n)


def mde(p1: float, n_per_arm: int, alpha: float = 0.05, power: float = 0.80) -> float:
    """Smallest absolute lift over p1 detectable with n clicks per arm (bisection on sample_size)."""
    lo, hi = 1e-6, 1 - p1 - 1e-9
    if n_per_arm <= 0 or sample_size(p1, p1 + hi, alpha, power) > n_per_arm:
        return math.inf
    for _ in range(80):
        mid = (lo + hi) / 2
        if sample_size(p1, p1 + mid, alpha, power) <= n_per_arm:
            hi = mid
        else:
            lo = mid
    return hi


def ab_test_verdict(p1: float, p2: float, cpc: float, budget_left: float, arms: int = 2, **kw) -> dict:
    """Can this A/B test be resolved with the money left? If not, say so."""
    n = sample_size(p1, p2, **kw)
    cost = n * arms * cpc
    affordable_n = int(budget_left / (arms * cpc)) if cpc > 0 else 0
    d = mde(p1, affordable_n, **kw) if affordable_n else math.inf
    return {"clicks_per_arm": n, "cost": round(cost, 2), "budget_left": round(budget_left, 2),
            "affordable": cost <= budget_left,
            "verdict": "affordable" if cost <= budget_left else "unaffordable test",
            "mde_with_budget": None if math.isinf(d) else round(d, 4),
            "detectable_rate_with_budget": None if math.isinf(d) else round(p1 + d, 4)}


def affordable_cpc(cap: float, cvr: float = 0.02) -> float:
    """Highest CPC at which a cell can meet its CPA cap at the planning conversion rate."""
    return cap * cvr


def required_cvr(cpc: float, cap: float) -> float:
    return cpc / cap if cap else math.inf


def p90(values: list[float]) -> float | None:
    if not values:
        return None
    v = sorted(values)
    i = 0.9 * (len(v) - 1)
    lo = int(math.floor(i))
    hi = min(lo + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (i - lo)
