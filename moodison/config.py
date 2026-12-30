"""Settings: defaults in code, overrides in the `settings` table.

Every threshold of every check lives here, so a person can read the whole policy in one file.
Overrides are validated: an unknown key is an error (it would otherwise be silently ignored).
"""
from __future__ import annotations

import copy
import json

DEFAULTS: dict = {
    "general": {
        "currency": "USD",
        "timezone": "Europe/Lisbon",
        "adapter": "demo",            # demo | zernio | csv
        "planning_cvr": 0.02,          # purchase conversion rate used before a cell has data
    },
    # --- switches -------------------------------------------------------------------------
    "automation": {
        "enabled": False,              # main switch for automatic execution (off by default)
        "kill_switch": False,          # engaged = no automated change at all, overrides every setting
        "per_check": {"exposure-guard": False, "bayes-kill": False, "spend-pace": False, "cpc-blowout": False},
        # The exposure guard may stop spend on its own even with the main switch off, when this is true.
        # The kill switch still wins.
        "exposure_override": False,
    },
    "hysteresis": {"confirm_hits": 2, "clear_misses": 2},
    # A dismissal is a snooze, not a delete: it expires, and a more severe reading reopens it.
    # Findings of these checks can never be dismissed (they protect cash, not opinions).
    "findings": {"dismiss_hours": 24, "undismissable": ["exposure-guard", "data-freshness"]},
    # Spend restatement: networks revise recent days; every sync re-reads this many past days.
    "sync": {"restate_days": 3},
    # Fail closed: a budget increase, resume or launch needs an active cash window and a cell with caps.
    "safety": {"require_window": True, "require_cell_caps": True, "reconcile_after_minutes": 2},
    "proposals": {"expiry_minutes": 30},
    # --- ledger ---------------------------------------------------------------------------
    "ledger": {
        "fallback_margin": 0.36,       # gross margin when a SKU has no cost row
        "fee_pct": 0.029,              # payment fee, share of collected amount
        "fee_fixed": 0.30,             # payment fee per order
        "refund_cogs_recovery": 0.0,   # share of COGS recovered on refund (0 = supplier keeps it)
        "refund_fee_recovery": 0.0,    # share of payment fees returned on refund
        "paid_mediums": ["cpc", "ppc", "paid", "paid_social", "paidsearch", "display"],
        # One paid channel per order. The first claimant in this list gets the credit (and the
        # commission, for partners and creators).
        "precedence": ["paid", "partner", "creator", "organic"],
        "collision_policy": "hold",    # hold | pay | void : commission when a paid click and a code both claim the order
        "count_held_commission": True, # held commission still counts as a cost until released (conservative)
    },
    # --- statistics -----------------------------------------------------------------------
    "stats": {
        "prior_sales": 1.0,            # Gamma prior: about one sale per cap spent
        "prior_spend_caps": 1.0,
        "kill_p": 0.95,
        "scale_p": 0.90,
        "scale_min_sales": 8,
        "scale_step": 0.20,            # budget increase per proposal
        "lag_default_hours": 24,
        "lag_min_orders": 20,          # orders with click time needed to estimate P90 lag
        "power": 0.80,
        "alpha": 0.05,
    },
    # --- portfolio statistics (v0.2, see docs/statistics.md) ----------------------------------
    # Empirical-Bayes pooling: each cell borrows strength from cells that share its package,
    # country, network and angle. theta = sales per cap-dollar (theta = 1 means CPA = cap).
    "pooling": {
        "enabled": True,
        "kappa": 2.0,                  # prior shape per cell: how much a cell trusts its groups
        "kappa_min": 0.5, "kappa_max": 8.0,
        "fit_min_cells": 30, "fit_min_sales": 50,   # fit kappa from data only above these
        "base_rate": 0.7,              # prior theta for a brand-new portfolio (sceptical: CPA = 1.43x cap)
        "base_strength": 10.0,         # pseudo-sales behind base_rate
        "strength": {"package": 8.0, "country": 6.0, "network": 6.0, "angle": 11.0, "network_angle": 25.0,
                     "moment": 8.0},
        "half_life_days": 45,          # older evidence counts less (sales and spend alike)
        "contribution_pseudo_orders": 5,
        "max_iter": 50, "tol": 0.001,
    },
    # Portfolio-level false-discovery control for kill and scale (Bayesian FDR, posterior expected FDP).
    "fdr": {
        "kill_q": 0.05, "kill_max_error": 0.10, "kill_min_exposure": 1.5,   # exposure in caps of matured spend
        "scale_q": 0.10, "scale_max_error": 0.15, "scale_min_sales": 8, "scale_hurdle": 0.15,  # scaling is reversible
        "lookback_days": 28,           # earlier decisions stay in the error budget for this long
        "holdout_share": 0.05,         # kill candidates kept at floor budget to measure false kills
        "holdout_min_candidates": 20,  # ... only when at least this many cells are killed in one sweep
        "holdout_epoch_days": 14,      # the holdout draw changes every 14 days (no permanent holdouts)
        "holdout_max_days": 14,        # and a cell is held out at most this long, then decided
        "recent_cash_days": 28,        # scale also needs matured contribution after ads > 0 over this window
        # The hard money stop (caps of matured spend with no ad sale) is bayes-kill.financial_stop_caps.
    },
    # Constrained Thompson-sampling allocator across cells (recommendations; increases need a person).
    "allocator": {"floor": 5.0, "ceiling": 50.0, "step_up": 0.20, "explore_share": 0.10, "explore_exposure": 2.0,
                  "draws": 32, "stage_threshold": 0.10, "seed": 7},
    # Campaign factory (see docs/factory.md).
    "factory": {"max_cells_per_batch": 200, "max_enumerate": 200000, "max_angles_per_slot": 3, "max_angle_share": 0.20,
                "account_fill": 0.80, "canary": [0.05, 0.25, 1.0], "canary_min_cells": 5, "stage_hours": 24,
                "halt_create_errors": 0.02, "halt_disapprovals": 0.05, "halt_exposure_share": 0.80,
                "limits_max_age_days": 30, "shingle_jaccard": 0.8, "retire_no_delivery_days": 14},
    # Job queue: share of each account's request budget reserved per lane.
    "jobs": {"lanes": {"safety": 0.20, "read": 0.30, "launch": 0.50}, "max_attempts": 6, "lease_seconds": 120,
             "backoff_base_seconds": 5},
    # --- checks: Madison's catalogue, scaled to $5-50/day -----------------------------------
    "spend-pace": {"open_high": 1.6, "critical_high": 2.2, "open_low": 0.4, "min_expected": 5.0, "budget_multiple": 2.0},
    "zero-delivery": {"min_day_impressions": 400, "window_hours": 3},
    "status-flip": {},
    "cpc-blowout": {"ratio": 5.0, "min_hour_spend": 10.0, "baseline_days": 28, "min_baseline_clicks": 20},
    "cpc-drift": {"open": 2.0, "critical": 3.0, "min_spend": 15.0, "baseline_days": 28, "min_baseline_clicks": 20},
    "frequency": {"max_meta": 2.5, "max_other": 3.0, "platforms": ["meta", "reddit", "tiktok"]},
    "budget-limited": {"days": 7, "open": 0.5, "rank_open": 0.5},
    "search-term-waste": {"spend_caps": 1.0, "days": 28, "top": 5},
    "keyword-waste": {"spend_caps": 1.5, "critical_caps": 4.0, "top": 5},
    "negative-conflict": {"top": 5},
    # No bare "free": many offers say "4th line free". Only phrases that mark people who will not buy.
    "off-brand": {"words": ["free wifi", "free sim", "free esim", "free data", "free internet", "hack", "crack", "jailbreak", "pocket wifi", "wifi rental", "job", "jobs",
                            "salary", "login", "log in", "customer service", "phone number", "torrent"],
                  "min_clicks": 1, "top": 5},
    "term-cpc-outlier": {"days": 7, "min_spend": 5.0, "min_cpc": 2.0, "ratio": 5.0, "top": 5},
    # --- checks added by Moodison ------------------------------------------------------------
    "contribution-guard": {"min_sales": 3, "loss_caps": 1.0, "cap_share_of_contribution": 0.6},
    # Worst-case delivery per day as a multiple of the daily budget. Google documents up to 2x and Meta up to
    # 1.75x (75% over). Unknown networks are treated as 2x until verified. Check these against current docs.
    "exposure-guard": {"warn": 0.80, "stop": 0.95, "lag_hours": 3, "min_budget": 1.0,
                       "overdelivery": {"google": 2.0, "microsoft": 2.0, "meta": 1.75, "reddit": 2.0, "tiktok": 2.0,
                                        "default": 2.0}},
    "data-freshness": {"api_hours": 3.0, "csv_hours": 24.0, "webhook_hours": 0.25, "lp_hours": 3.0},
    # The one source of the hard money stop: this many caps of matured spend with no ad sale.
    "bayes-kill": {"financial_stop_caps": 3.0, "regret_horizon_days": 14,
                   # optional: offer a keep-alive trickle instead of a full pause when the priced regret is small
                   "trickle": {"enabled": False, "daily_budget": 0.50, "max_regret": 2.0}},
    # Scale is evidence only; the allocator is the one writer of target budgets. Each scale card carries a
    # loss contract: reserved risk R = risk_share x weekly budget, checked as ES at es_level >= -R.
    "bayes-scale": {"risk_share": 0.02, "contract_days": 7, "es_level": 0.01, "draws": 4000, "seed": 5},
    "cpc-affordability": {"min_clicks": 10, "ratio": 1.5, "pause_clicks": 40},
    "funnel-step-drop": {"hours": 48, "min_views": 40, "cta_rate": 0.08, "min_cta": 12, "checkout_rate": 0.15},
    "click-to-lp-loss": {"hours": 24, "min_clicks": 20, "search_loss": 0.35, "social_loss": 0.50, "critical_ratio": 0.20},
    "purchase-reconciliation": {"order_minutes": 15, "upload_hours": 24, "min_orders": 10, "match_rate": 0.90},
    # Beta-Binomial against the package's refund rate, on orders older than the refund lag P90.
    "refund-spike": {"days": 7, "min_orders": 5, "multiple": 2.0, "p": 0.95, "prior_orders": 10,
                     "lag_hours_default": 72, "lag_hours_max": 168, "lag_min_refunds": 10, "floor_rate": 0.02},
    "partner-code-collision": {},
    "loss-contract": {},
    # v0.3 -----------------------------------------------------------------------------------------
    "negative-mining": {"days": 56, "min_clicks": 30, "q": 0.10, "max_n": 3, "top": 20, "prior": 0.5,
                        "protect_conversions": 1},
    "calibration": {"bins": 5, "resolve_caps": 3.0, "min_resolved": 10},
    "simulate": {"paths": 1000, "horizon_days": 28, "seed": 11, "refund_rate": 0.04, "refund_cost_share": 0.5,
                 "delivery_sd": 0.15, "overdelivery_day_p": 0.05, "market_shape": 50.0, "max_matrix": 20_000_000},
    "moments": {"draft_days_before": 14, "retire_after_end": True},
    "adversary": {"seed": 3, "replays": 50, "fraud_share": 0.40, "outage_hours": 6, "overdelivery": 2.0},
    "geo-leak": {"days": 7, "share": 0.10, "min_spend": 5.0},
    "tracking-break": {"hours": 24, "min_clicks": 30},
    # --- money for models ---------------------------------------------------------------------
    "llm": {"daily_budget_usd": 1.0, "enabled": True},
    # Model spend targets at scale (engineering targets, see docs/scale.md).
    "ai": {"launch_cost_per_cell": 0.01, "weekly_cost_per_active_cell": 0.01, "max_share_of_spend": 0.005,
           "cache_days": 90, "purpose_budgets": {"angles": 0.30, "localise": 0.30, "triage": 0.20, "other": 0.20}},
}

# Checks whose changes may ever run without a person (pauses and budget cuts only). Increases and
# resumes are human-only, whatever the settings say.
AUTO_CHECKS = {"exposure-guard", "bayes-kill", "spend-pace", "cpc-blowout", "contribution-guard", "refund-spike",
               "cpc-affordability"}

SEARCH_PLATFORMS = {"google", "microsoft", "bing"}


def merged(base: dict, patch: dict, path: str = "") -> dict:
    out = copy.deepcopy(base)
    for k, v in patch.items():
        if k not in base:
            raise KeyError(f"unknown setting: {path}{k}")
        if isinstance(base[k], dict) and isinstance(v, dict) and k != "per_check" and base[k]:
            out[k] = merged(base[k], v, f"{path}{k}.")
        elif k == "per_check" and isinstance(v, dict):
            bad = [c for c in v if c not in AUTO_CHECKS]
            if bad:
                raise KeyError(f"automation is not allowed for: {', '.join(bad)} (pauses and cuts only)")
            out[k] = {**base[k], **{c: bool(x) for c, x in v.items()}}
        else:
            out[k] = v
    return out


def load(con) -> dict:
    s = copy.deepcopy(DEFAULTS)
    for r in con.execute("select k, v from settings"):
        if r["k"] in s:
            try:
                s = merged(s, {r["k"]: json.loads(r["v"])})
            except (KeyError, ValueError):
                continue  # a stale key from an older version: ignore, keep defaults
    return s


def save(con, patch: dict) -> dict:
    """Validate and store a partial settings patch. Returns the new full settings."""
    cur = load(con)
    new = merged(cur, patch)  # raises KeyError on an unknown key
    for k in patch:
        con.execute("insert or replace into settings values(?,?)", (k, json.dumps(new[k])))
    return new
