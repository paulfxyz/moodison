"""SQLite storage (WAL). One file, one schema, no ORM.

Every money amount is stored in the account currency (USD by default). Every timestamp is stored as
ISO-8601 UTC. Reporting days ("date" columns of ad metrics) are account-local dates, as the ad
networks report them; order timestamps are converted to the reporting time zone before joins.
"""
from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT NOT NULL);

-- plan: windows, channels, cells
CREATE TABLE IF NOT EXISTS windows(window TEXT PRIMARY KEY, start TEXT, end TEXT, cash_cap REAL NOT NULL);
CREATE TABLE IF NOT EXISTS channel_caps(window TEXT, channel TEXT, cash_cap REAL NOT NULL, PRIMARY KEY(window, channel));
CREATE TABLE IF NOT EXISTS cells(cell TEXT PRIMARY KEY, play TEXT, country TEXT, pack TEXT, sku TEXT,
  cpa_cap REAL NOT NULL, daily_cap REAL, total_cap REAL, window TEXT, landing TEXT,
  intended_geo TEXT DEFAULT '', planning_cvr REAL, notes TEXT DEFAULT '',
  moment TEXT DEFAULT '', audience TEXT DEFAULT '', language TEXT DEFAULT '', angle TEXT DEFAULT '',
  network TEXT DEFAULT '', template_id TEXT DEFAULT '', state TEXT DEFAULT 'live', created_at TEXT);
CREATE TABLE IF NOT EXISTS sku_costs(sku TEXT PRIMARY KEY, unit_cost REAL NOT NULL, list_price REAL, label TEXT);
CREATE TABLE IF NOT EXISTS partners(id TEXT PRIMARY KEY, name TEXT, kind TEXT DEFAULT 'partner',
  commission_pct REAL DEFAULT 0, flat_fee REAL DEFAULT 0, codes TEXT DEFAULT '', status TEXT DEFAULT 'active');

-- ad network data
CREATE TABLE IF NOT EXISTS campaigns(id TEXT PRIMARY KEY, platform TEXT, account TEXT, name TEXT, cell TEXT,
  status TEXT, daily_budget REAL, budget_type TEXT, currency TEXT DEFAULT 'USD', updated_at TEXT);
CREATE TABLE IF NOT EXISTS snapshots(ts TEXT, date TEXT, campaign_id TEXT, status TEXT, daily_budget REAL,
  spend REAL, impressions INTEGER, clicks INTEGER, reach7 INTEGER, impressions7 INTEGER);
CREATE INDEX IF NOT EXISTS snapshots_c ON snapshots(campaign_id, ts);
CREATE TABLE IF NOT EXISTS daily_metrics(date TEXT, campaign_id TEXT, platform TEXT, cell TEXT, spend REAL DEFAULT 0,
  impressions INTEGER DEFAULT 0, clicks INTEGER DEFAULT 0, platform_conversions REAL DEFAULT 0,
  lost_is_budget REAL, lost_is_rank REAL, PRIMARY KEY(date, campaign_id));
CREATE TABLE IF NOT EXISTS search_terms(date TEXT, platform TEXT, campaign_id TEXT, term TEXT, clicks INTEGER DEFAULT 0,
  impressions INTEGER DEFAULT 0, spend REAL DEFAULT 0, conversions REAL DEFAULT 0, cell TEXT,
  PRIMARY KEY(date, platform, campaign_id, term));
CREATE TABLE IF NOT EXISTS keywords(platform TEXT, campaign_id TEXT, ad_group TEXT, keyword TEXT, match_type TEXT,
  status TEXT DEFAULT 'enabled', spend REAL DEFAULT 0, clicks INTEGER DEFAULT 0, conversions REAL DEFAULT 0,
  PRIMARY KEY(platform, campaign_id, ad_group, keyword, match_type));
CREATE TABLE IF NOT EXISTS negatives(platform TEXT, campaign_id TEXT, ad_group TEXT DEFAULT '', keyword TEXT,
  match_type TEXT, scope TEXT DEFAULT 'campaign', PRIMARY KEY(platform, campaign_id, ad_group, keyword, match_type));
CREATE TABLE IF NOT EXISTS geo_spend(date TEXT, campaign_id TEXT, country TEXT, network TEXT DEFAULT '',
  spend REAL DEFAULT 0, clicks INTEGER DEFAULT 0, PRIMARY KEY(date, campaign_id, country, network));

-- first-party data
CREATE TABLE IF NOT EXISTS order_events(id INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL,
  event_type TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', ts TEXT NOT NULL, sku TEXT, qty INTEGER DEFAULT 1,
  gross REAL DEFAULT 0, discount REAL DEFAULT 0, tax REAL DEFAULT 0, amount REAL DEFAULT 0, currency TEXT DEFAULT 'USD',
  coupon TEXT, click_id TEXT, click_ts TEXT, utm_source TEXT, utm_medium TEXT, utm_campaign TEXT, cell TEXT,
  partner_id TEXT, received_at TEXT, raw TEXT,
  fx_rate REAL DEFAULT 1.0, unit_cost REAL, partner_rate REAL,
  UNIQUE(order_id, event_type, ref));
CREATE TRIGGER IF NOT EXISTS order_events_no_update BEFORE UPDATE ON order_events
  BEGIN SELECT RAISE(ABORT, 'order_events is append-only'); END;
CREATE TRIGGER IF NOT EXISTS order_events_no_delete BEFORE DELETE ON order_events
  BEGIN SELECT RAISE(ABORT, 'order_events is append-only'); END;
CREATE TABLE IF NOT EXISTS commission_holds(order_id TEXT PRIMARY KEY, partner_id TEXT, reason TEXT,
  status TEXT DEFAULT 'held', created_at TEXT, decided_at TEXT, decided_by TEXT);
CREATE TABLE IF NOT EXISTS lp_events(ts TEXT, cell TEXT, type TEXT, utm_source TEXT, click_id TEXT);
CREATE INDEX IF NOT EXISTS lp_events_c ON lp_events(cell, ts);
CREATE TABLE IF NOT EXISTS checkout_orders(order_id TEXT PRIMARY KEY, ts TEXT, amount REAL, source TEXT);
CREATE TABLE IF NOT EXISTS uploads(order_id TEXT, platform TEXT, status TEXT, ts TEXT, acked_at TEXT,
  PRIMARY KEY(order_id, platform));
CREATE TABLE IF NOT EXISTS feeds(name TEXT PRIMARY KEY, kind TEXT, last_ok TEXT, last_error TEXT, last_error_at TEXT);

-- decisions and safety
CREATE TABLE IF NOT EXISTS findings(id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT UNIQUE, check_id TEXT,
  severity TEXT, platform TEXT, target TEXT, campaign_id TEXT, cell TEXT, title TEXT, detail TEXT, data TEXT,
  status TEXT DEFAULT 'pending', opened_at TEXT, first_seen TEXT, last_seen TEXT, resolved_at TEXT,
  hits INTEGER DEFAULT 1, misses INTEGER DEFAULT 0, label TEXT, dismissed_until TEXT, dismissed_severity TEXT);
CREATE TABLE IF NOT EXISTS check_status(check_id TEXT PRIMARY KEY, status TEXT, reason TEXT, ts TEXT);
CREATE TABLE IF NOT EXISTS proposals(id INTEGER PRIMARY KEY AUTOINCREMENT, idem_key TEXT UNIQUE, finding_key TEXT,
  check_id TEXT, action TEXT, platform TEXT, campaign_id TEXT, target TEXT, params TEXT, before TEXT, after TEXT,
  reason TEXT, kind TEXT DEFAULT 'performance', status TEXT DEFAULT 'staged', auto INTEGER DEFAULT 0,
  created_at TEXT, expires_at TEXT, decided_by TEXT, decided_at TEXT, result TEXT, group_id TEXT);
CREATE TABLE IF NOT EXISTS audit_log(seq INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, actor TEXT, action TEXT,
  subject TEXT, data TEXT, prev_hash TEXT, hash TEXT);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
  BEGIN SELECT RAISE(ABORT, 'audit_log is append-only'); END;
CREATE TABLE IF NOT EXISTS runs(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, source TEXT, rows INTEGER,
  findings INTEGER, opened INTEGER, resolved INTEGER, unknown INTEGER, error TEXT);

-- memory and models
CREATE TABLE IF NOT EXISTS experiments(id INTEGER PRIMARY KEY AUTOINCREMENT, hypothesis TEXT, cell TEXT, play TEXT,
  angle TEXT, geo TEXT, offer TEXT, start TEXT, end TEXT, spend REAL DEFAULT 0, sales INTEGER DEFAULT 0,
  posterior TEXT, decision TEXT DEFAULT 'running', tags TEXT DEFAULT '', notes TEXT DEFAULT '', created_at TEXT);
CREATE TABLE IF NOT EXISTS model_usage(ts TEXT, day TEXT, model TEXT, tier TEXT, purpose TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, cost REAL, ok INTEGER);
CREATE TABLE IF NOT EXISTS llm_reservations(id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, purpose TEXT, amount REAL,
  status TEXT DEFAULT 'held', created_at TEXT);
CREATE TABLE IF NOT EXISTS llm_cache(key TEXT PRIMARY KEY, purpose TEXT, model TEXT, response TEXT, cost REAL,
  created_at TEXT, expires_at TEXT, hits INTEGER DEFAULT 0);

-- v0.2: money correctness
CREATE TABLE IF NOT EXISTS fx_rates(date TEXT, currency TEXT, rate REAL NOT NULL, PRIMARY KEY(date, currency));
CREATE TABLE IF NOT EXISTS partner_fees(id INTEGER PRIMARY KEY AUTOINCREMENT, partner_id TEXT NOT NULL, date TEXT NOT NULL,
  amount REAL NOT NULL, note TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS campaign_map(campaign_id TEXT PRIMARY KEY, cell TEXT NOT NULL, source TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS budget_reservations(proposal_id INTEGER PRIMARY KEY, campaign_id TEXT, amount REAL,
  status TEXT DEFAULT 'held', created_at TEXT, released_at TEXT);

-- v0.2: incremental facts (see facts.py). Trigger bodies avoid OR IGNORE: an outer upsert would override it.
CREATE TABLE IF NOT EXISTS order_facts(order_id TEXT PRIMARY KEY, cell TEXT, date TEXT, channel TEXT, ads INTEGER,
  sold INTEGER, contribution REAL, commission REAL, refund_share REAL, net_revenue REAL, ts TEXT, econ TEXT);
CREATE INDEX IF NOT EXISTS order_facts_d ON order_facts(date);
CREATE TABLE IF NOT EXISTS facts_meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TRIGGER IF NOT EXISTS holds_dirty_i AFTER INSERT ON commission_holds
  BEGIN INSERT INTO dirty_orders SELECT new.order_id WHERE NOT EXISTS(SELECT 1 FROM dirty_orders WHERE order_id=new.order_id); END;
CREATE TRIGGER IF NOT EXISTS holds_dirty_u AFTER UPDATE ON commission_holds
  BEGIN INSERT INTO dirty_orders SELECT new.order_id WHERE NOT EXISTS(SELECT 1 FROM dirty_orders WHERE order_id=new.order_id); END;
CREATE TRIGGER IF NOT EXISTS holds_dirty_d AFTER DELETE ON commission_holds
  BEGIN INSERT INTO dirty_orders SELECT old.order_id WHERE NOT EXISTS(SELECT 1 FROM dirty_orders WHERE order_id=old.order_id); END;
CREATE INDEX IF NOT EXISTS order_facts_cd ON order_facts(cell, date);
CREATE TABLE IF NOT EXISTS cell_day(cell TEXT, date TEXT, spend REAL DEFAULT 0, clicks INTEGER DEFAULT 0,
  impressions INTEGER DEFAULT 0, orders INTEGER DEFAULT 0, sales INTEGER DEFAULT 0, contribution REAL DEFAULT 0,
  ads_sales INTEGER DEFAULT 0, ads_contribution REAL DEFAULT 0, PRIMARY KEY(cell, date));
CREATE TABLE IF NOT EXISTS dirty_orders(order_id TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS dirty_cell_days(cell TEXT NOT NULL, date TEXT NOT NULL, PRIMARY KEY(cell, date));
CREATE TRIGGER IF NOT EXISTS order_events_dirty AFTER INSERT ON order_events
  BEGIN INSERT INTO dirty_orders SELECT new.order_id WHERE NOT EXISTS(SELECT 1 FROM dirty_orders WHERE order_id=new.order_id); END;
CREATE TRIGGER IF NOT EXISTS daily_metrics_dirty_i AFTER INSERT ON daily_metrics WHEN new.cell IS NOT NULL
  BEGIN INSERT INTO dirty_cell_days SELECT new.cell, new.date WHERE NOT EXISTS(SELECT 1 FROM dirty_cell_days WHERE cell=new.cell AND date=new.date); END;
CREATE TRIGGER IF NOT EXISTS daily_metrics_dirty_u AFTER UPDATE ON daily_metrics
  BEGIN INSERT INTO dirty_cell_days SELECT new.cell, new.date WHERE new.cell IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM dirty_cell_days WHERE cell=new.cell AND date=new.date);
        INSERT INTO dirty_cell_days SELECT old.cell, old.date WHERE old.cell IS NOT NULL
          AND NOT EXISTS(SELECT 1 FROM dirty_cell_days WHERE cell=old.cell AND date=old.date); END;
CREATE TRIGGER IF NOT EXISTS daily_metrics_dirty_d AFTER DELETE ON daily_metrics WHEN old.cell IS NOT NULL
  BEGIN INSERT INTO dirty_cell_days SELECT old.cell, old.date WHERE NOT EXISTS(SELECT 1 FROM dirty_cell_days WHERE cell=old.cell AND date=old.date); END;

-- v0.2: portfolio statistics
CREATE TABLE IF NOT EXISTS portfolio_decisions(date TEXT, cell TEXT, family TEXT, error REAL, executed_at TEXT, proposal_id INTEGER,
  PRIMARY KEY(date, cell, family));
CREATE TABLE IF NOT EXISTS group_effects(dim TEXT, level TEXT, effect REAL, sales REAL, exposure REAL, fitted_at TEXT,
  PRIMARY KEY(dim, level));

-- v0.2: campaign factory, job queue, decision groups (see factory.py, jobs.py, rollup.py)
CREATE TABLE IF NOT EXISTS templates(id TEXT, version INTEGER, body TEXT, created_at TEXT, PRIMARY KEY(id, version));
CREATE TABLE IF NOT EXISTS ad_accounts(account_id TEXT PRIMARY KEY, network TEXT, currency TEXT DEFAULT 'USD',
  timezone TEXT DEFAULT '', max_active INTEGER, daily_spend_cap REAL, status TEXT DEFAULT 'active');
CREATE TABLE IF NOT EXISTS network_limits(network TEXT PRIMARY KEY, min_daily REAL, max_daily REAL, max_campaigns INTEGER,
  learning_days INTEGER, learning_events INTEGER, ops_per_day INTEGER, qps REAL, structure TEXT, verified_at TEXT, source TEXT);
CREATE TABLE IF NOT EXISTS factory_cells(cell_id TEXT PRIMARY KEY, template_id TEXT, template_version INTEGER, axes TEXT,
  network TEXT, account TEXT, name TEXT, utm TEXT, fingerprint TEXT UNIQUE, daily_budget REAL, state TEXT,
  batch_id TEXT, campaign_id TEXT, created_at TEXT, updated_at TEXT, live_at TEXT, retired_at TEXT, retire_reason TEXT);
CREATE INDEX IF NOT EXISTS factory_cells_b ON factory_cells(batch_id, state);
CREATE TABLE IF NOT EXISTS batches(id TEXT PRIMARY KEY, kind TEXT, template_id TEXT, manifest TEXT, manifest_hash TEXT,
  state TEXT, stage INTEGER DEFAULT 0, cells INTEGER, max_daily REAL, max_total REAL, created_at TEXT, approved_by TEXT,
  approved_at TEXT, approved_hash TEXT, stage_at TEXT, halted TEXT);
CREATE TABLE IF NOT EXISTS jobs(id INTEGER PRIMARY KEY AUTOINCREMENT, priority INTEGER, kind TEXT, network TEXT,
  account TEXT, payload TEXT, idem_key TEXT UNIQUE, state TEXT DEFAULT 'queued', attempts INTEGER DEFAULT 0,
  not_before TEXT, lease_until TEXT, created_at TEXT, done_at TEXT, result TEXT, batch_id TEXT);
CREATE INDEX IF NOT EXISTS jobs_q ON jobs(state, priority, id);
CREATE TABLE IF NOT EXISTS decision_groups(id TEXT PRIMARY KEY, created_at TEXT, check_id TEXT, action TEXT, severity TEXT,
  scope TEXT, title TEXT, cells INTEGER, findings INTEGER, dollars REAL, finding_keys TEXT, examples TEXT,
  manifest_hash TEXT, status TEXT DEFAULT 'open', decided_by TEXT, decided_at TEXT, result TEXT);

-- v0.3: moments, calibration, loss contracts, negative mining, simulations, adversary runs
CREATE TABLE IF NOT EXISTS moments(id TEXT PRIMARY KEY, country TEXT DEFAULT '*', start TEXT NOT NULL, end TEXT NOT NULL,
  type TEXT DEFAULT 'holiday', label TEXT DEFAULT '', template_id TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS decision_snapshots(date TEXT, cell TEXT, family TEXT, p_fine REAL, decision TEXT, executed INTEGER DEFAULT 0,
  outcome INTEGER, resolved_at TEXT, PRIMARY KEY(date, cell, family));
CREATE TABLE IF NOT EXISTS calibration_runs(date TEXT PRIMARY KEY, n INTEGER, brier REAL, log_score REAL, promised_false_kill REAL,
  realised_false_kill REAL, holdouts INTEGER, table_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS loss_contracts(id INTEGER PRIMARY KEY AUTOINCREMENT, proposal_id INTEGER UNIQUE, cell TEXT, campaign_id TEXT,
  old_budget REAL, new_budget REAL, risk_r REAL, predicted_p50 REAL, predicted_es REAL, start TEXT, until TEXT,
  status TEXT DEFAULT 'open', realised REAL, receipt TEXT, created_at TEXT, settled_at TEXT);
CREATE TABLE IF NOT EXISTS negative_proposals(id INTEGER PRIMARY KEY AUTOINCREMENT, platform TEXT, ngram TEXT, match_type TEXT,
  waste_clicks INTEGER, waste_spend REAL, conv_clicks INTEGER, log_odds REAL, p REAL, q REAL, campaigns TEXT,
  status TEXT DEFAULT 'proposed', created_at TEXT, UNIQUE(platform, ngram, match_type));

-- indexes for portfolio-sized sweeps
CREATE INDEX IF NOT EXISTS daily_metrics_cell ON daily_metrics(cell, date);
CREATE INDEX IF NOT EXISTS daily_metrics_camp ON daily_metrics(campaign_id, date);
CREATE INDEX IF NOT EXISTS snapshots_d ON snapshots(date, campaign_id, ts);
CREATE INDEX IF NOT EXISTS order_events_cell ON order_events(cell);
CREATE INDEX IF NOT EXISTS order_events_type ON order_events(event_type, ts);
CREATE INDEX IF NOT EXISTS findings_status ON findings(status, check_id);
CREATE INDEX IF NOT EXISTS proposals_status ON proposals(status, campaign_id);
CREATE INDEX IF NOT EXISTS search_terms_c ON search_terms(campaign_id, date);
CREATE INDEX IF NOT EXISTS lp_events_ts ON lp_events(ts);
CREATE INDEX IF NOT EXISTS geo_spend_c ON geo_spend(campaign_id, date);
CREATE INDEX IF NOT EXISTS campaigns_cell ON campaigns(cell);
"""

# Columns added after v0.1.0. `connect` adds any that an older database lacks.
MIGRATIONS = {
    "cells": {"moment": "TEXT DEFAULT ''", "audience": "TEXT DEFAULT ''", "language": "TEXT DEFAULT ''",
              "angle": "TEXT DEFAULT ''", "network": "TEXT DEFAULT ''", "template_id": "TEXT DEFAULT ''",
              "state": "TEXT DEFAULT 'live'", "created_at": "TEXT"},
    "order_events": {"fx_rate": "REAL DEFAULT 1.0", "unit_cost": "REAL", "partner_rate": "REAL"},
    "findings": {"dismissed_until": "TEXT", "dismissed_severity": "TEXT"},
    "proposals": {"group_id": "TEXT"},
    "portfolio_decisions": {"executed_at": "TEXT", "proposal_id": "INTEGER"},
    "batches": {"moment": "TEXT DEFAULT ''"},
}


def migrate(con: sqlite3.Connection) -> None:
    for table, cols in MIGRATIONS.items():
        have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
        for col, decl in cols.items():
            if col not in have:
                con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {decl}")



def db_path() -> str:
    return os.environ.get("MOODISON_DB", str(Path.cwd() / "moodison.db"))


def connect(path: str | None = None) -> sqlite3.Connection:
    """Open the database in WAL mode with row access by name, and make sure the schema exists."""
    p = path or db_path()
    if p != ":memory:":
        Path(p).parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p, timeout=30, isolation_level=None, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA synchronous=NORMAL")
    con.execute("PRAGMA temp_store=MEMORY")
    con.execute("PRAGMA cache_size=-65536")
    # tables first (an old database may lack new columns that the indexes below need)
    head, _, _ = SCHEMA.partition("-- indexes for portfolio-sized sweeps")
    try:
        con.executescript(head)
    except sqlite3.OperationalError:
        pass
    migrate(con)
    con.executescript(SCHEMA)
    return con


@contextmanager
def tx(con: sqlite3.Connection):
    """A short write transaction. Nested use is safe (inner blocks join the outer one)."""
    if con.in_transaction:
        yield con
        return
    con.execute("BEGIN IMMEDIATE")
    try:
        yield con
        con.execute("COMMIT")
    except BaseException:
        con.execute("ROLLBACK")
        raise


def rows(con, sql: str, args=()) -> list[dict]:
    return [dict(r) for r in con.execute(sql, args)]


def one(con, sql: str, args=()) -> dict | None:
    r = con.execute(sql, args).fetchone()
    return dict(r) if r else None
