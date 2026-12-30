# Changelog

## v0.3.0 (2026-12-30)

Honest numbers and hostile days. Built from the third audit by Kimi K3.1 Pro and Qwen4 Max ([docs/audit-round-3.md](docs/audit-round-3.md)). Every fix has a regression test in `tests/test_round3_bugs.py`, and every feature has tests in `tests/test_round3_features.py`.

### Fixed

- Decisions ran on paused or retired cells. They are now `inactive`: used to fit the model, never acted on.
- Rolling FDR charged the same kill again every day. Only executed decisions are charged, and the lookback skips today only.
- Hard money stops used up the kill error budget. They are now their own family, `money_stop`.
- `waterfill` could spend more than the budget when floors did not fit. It returns the best feasible prefix and checks invariants.
- Exploration could spill past its reserve.
- Scale mixed time horizons. It uses one decayed, matured basis plus a 28-day recent-cash guard.
- The pooled prior counted unmatured sales. It now uses matured `k`.
- Holdouts were permanent and counted never-killed cells. They rotate every 14 days, last at most 14 days and count the executed subset only. Holdout spend is reported as experiment cost.
- A zero-contribution cell fell back to 1.5 × cap in the allocator. It now gets no money and is listed as skipped, with a reason.
- `sibling_cut` ignored reserved headroom.
- Decayed counts were treated as exact Poisson counts. They are now scaled by the variance inflation ρ.
- Two writers of target budgets could compound to +44% a day. The allocator is the only writer.
- refund-spike paused on 1 refund in 5 young orders. It now uses a Beta-Binomial against the package rate, on matured orders only. The package rate is shrunk toward the shop rate, and the refund lag is capped at 7 days.
- partner-code-collision assumed a missing hold row meant a hold. It now reads as `absent`.
- `_spend_to_kill` returned a sentinel number. It returns `None`, and the card says the kill line is out of reach.
- `financial_stop_caps` lived in two places. One source: `bayes-kill.financial_stop_caps`.
- The off-brand list had bare "free". It now has phrases like "free wifi" and "free esim".
- A staged budget cut could block a pause on the same campaign. A pause now supersedes it (found by adversary mode).

### Added

- Negative-keyword mining (`moodison negatives`, check `negative-mining`).
- Self-calibration: Brier and log scores, a calibration table and a calibration certificate in the brief (`moodison calibration`).
- What-if simulator (`moodison simulate`, `POST /api/simulate`), see [docs/simulator.md](docs/simulator.md).
- Moment calendar (`moodison moments list|add`, check `moment-ended`, drafts 14 days ahead).
- Priced regret on kill cards and an optional $0.50/day keep-alive trickle.
- Loss contracts on scale cards, with rollback and receipts (check `loss-contract`, `GET /api/contracts`).
- Adversary mode (`moodison adversary`, `POST /api/adversary`), see [docs/adversary.md](docs/adversary.md).
- Dashboard: a What-if tab with the simulator, the calibration certificate, moments and negatives.
- Roadmap: seven larger ideas from the audit.

### Changed

- 28 checks (was 25). bayes-scale is evidence for the allocator and no longer stages its own budget change.
- Wait cards show "out of reach" instead of a made-up dollar amount.
- 182 tests run in CI, plus the slow 50,000-cell benchmark.

## v0.2.0 (2026-12-30)

Penny campaigns at scale: from 10 cells to 50,000, each at $5 to $50 a day, with people approving and a deterministic safety kernel. Built from the second three-model audit ([docs/audit-round-2.md](docs/audit-round-2.md)).

### Fixed

- A malformed order row could stop every later sweep. Events are now validated before insert.
- Proposal dedupe ignored kind and parameters. Safety proposals now supersede performance ones.
- The kill switch was read once per sweep. It is now re-read before each automatic change.
- Sync wrote only today's metrics and wiped `lost_is_*`. Recent days are restated, and the upsert uses named columns.
- Zernio pagination stopped at 5,000 campaigns. It now follows the cursor to the end and raises on truncation.
- exposure-guard cut one campaign and could raise a budget. It now cuts every sibling fairly and never raises a budget.
- Race between the cap check and execution; `resume` had no cap check; unverified increases were not counted. Fixed with atomic reservations.
- Increases now fail closed with no cash window, no cell cap, a non-daily budget or another currency. Real cuts always pass.
- Dismissals lasted forever. They now snooze for 24 h and reopen on escalation, and findings keep their id and label.
- Partner and organic orders counted as ad sales in kill and scale.
- Cell ids are no longer read from campaign names alone (the old pattern read `W10` as a cell).
- Amounts in other currencies are converted with `fx_rates`.
- Emergency stop skipped blank statuses and re-listed the account per verify.
- Timeouts were marked failed. Their outcome is now `unknown` and is settled by a reconciler; `executing` can no longer stick.
- Auth was optional, the actor could be spoofed and MCP clients could approve.
- The webhook marked orders fresh before validating; partial refunds without a ref collapsed into one.
- Overdelivery is set per network (Meta 1.75, others 2.0) instead of 1.0 outside Google.
- Arbitrary `per_check` keys allowed automatic scaling.
- The ledger summary dropped unmapped spend.
- Flat partner fees repeated every period.
- SKU cost and commission changes rewrote past profit.
- Freshness stayed fresh after a failed sync.
- The dashboard's scale advice lacked the profit gate.
- Pausing dropped unreported spend from exposure.
- N+1 queries in the ledger, campaign state and cell numbers.
- The model number guard confused "$5" and "5%"; the model budget could be overspent by concurrent calls.
- `get_campaign` re-listed the whole account.

### Added

- Empirical-Bayes pooling across package, country, network, angle and network × angle (`portfolio.py`), with formulas and defaults in docs/statistics.md.
- Portfolio false-discovery control for kill (q 5%) and scale (q 10%), a 3-cap budget-exhausted stop and a 5% kill holdout.
- Constrained Thompson-sampling cell allocator (`cellalloc.py`): floors, ceilings, group caps, exploration reserve, vectorised.
- Campaign factory (`factory.py`): templates, pairwise selection, stable cell ids, dedupe, names and UTMs, sharding across ad accounts, immutable manifests with hash-bound approval, paused creation, verify, canary release and retirement. Docs in docs/factory.md.
- Priority job queue with rate-limit lanes, leases and retries (`jobs.py`).
- Finding roll-ups into decision groups with hash-bound approval (`rollup.py`).
- Incremental `order_facts` and `cell_day` (`facts.py`), a storage interface (`store.py`) and a 50,000-cell benchmark (`moodison bench`, `bench.py`). Docs in docs/scale.md.
- Model helpers for angles, localisation and search-term triage with a cache and per-campaign cost targets (`ai.py`).
- Role tokens (`MOODISON_API_TOKENS`), `MOODISON_MCP_APPROVE`, a learning-phase interlock, network limits with a verification date, and ad accounts.
- API: `GET /api/portfolio`, `POST /api/factory/batches`, `GET /api/batches/{id}`, `POST /api/batches/{id}/approve|verify|advance`, `POST /api/groups/{id}/approve`.
- CLI: `moodison bench`, `moodison factory draft|show|approve`.
- Dashboard: a Portfolio tab with decision groups, batches awaiting approval and the allocator plan.

### Changed

- `moodison serve` refuses a non-loopback host (such as `0.0.0.0`, the Docker default) without API tokens.
- numpy is now a dependency.
- Kill and scale use the pooled decision by default (`pooling.enabled`).

### Known limits

- Only the demo adapter creates campaigns. Zernio and direct-network creation are next, and Zernio budget writes are still behind a flag.
- Network limits in the demo are placeholders.
- The sweep does not use the storage interface yet.
- At 50,000 cells, `run_checks` takes 20 to 31 s and the first `facts.rebuild` takes about 16 s.
- The allocator uses the base prior for cells with no spend.

## v0.1.0 (2026-12-30)

First release. Madison's cheerful companion, in Python.

### Added

- Profit ledger: append-only order events (purchase, refund, partial refund), dedupe on order, event type and reference; contribution per order after COGS (per SKU, or a fallback margin), discounts, payment fees, refunds and commission; attribution precedence and commission holds for paid-click and partner-code collisions; cell and channel rollups.
- Statistics: Gamma-Poisson CPA posterior, kill table (2.0 / 3.74 / 5.3 / 6.75 / 8.15 caps), kill / wait / hold / scale decisions on matured spend, Beta conversion rates, sample size and minimum detectable effect, affordable CPC.
- 25 checks in four groups (delivery, search, money, tracking) with hysteresis, a financial-critical bypass and a data-freshness interlock.
- Safety kernel: exposure at four cap levels, budget guard, staged proposals with diffs, 30-minute expiry, re-read before execution, atomic claim, idempotency keys, verification, kill switch, emergency stop, hash-chained append-only audit log.
- Adapters: Zernio (read, pause, resume; budget writes behind a flag), CSV import, signed order webhook, demo; stubs for Google Ads, Microsoft Ads, Meta and Reddit.
- Allocator: Thompson sampling on profit per acquisition dollar, at most 20% moved per week, 10% exploration reserve, recommendations only.
- Experiment memory with a warning before repeating a failed test.
- Decision replay: naive 2x rule against the Bayesian rule.
- Daily brief built from ledger numbers; optional model polish with a number guard.
- Model routing through Runware with a daily budget; company brain; five writing skills (daily brief, weekly review, ad copy, landing audit, search-term triage).
- FastAPI JSON API and dashboard (Findings, Approvals, Ledger, Decisions, Allocator, Experiments, Settings, Audit log).
- MCP endpoint with list_findings, list_proposals, approve, reject, ledger_summary, decisions, mde, brief.
- CLI: `moodison sweep | brief | replay | mde | import-csv | write | seed | audit-verify | serve`.
- Synthetic demo data (six cells, three partners, one creator, planted problems).
- Dockerfile, fly.toml example, 42 tests.

### Known limits

- The Zernio budget-change request body is not yet confirmed; budget proposals through Zernio become manual until `ZERNIO_BUDGET_WRITES=1`.
- Direct Google, Microsoft, Meta and Reddit adapters are stubs.
- No checkout probe and no offline conversion uploads yet.
- Runware model identifiers and per-token prices were checked against the Runware catalogue on 30 Dec 2026, and all five models answered a live test call. Claude 5.x models are sent without `temperature`, which Runware rejects for them.
