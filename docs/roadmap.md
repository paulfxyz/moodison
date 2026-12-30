# Roadmap

The build order below follows the three audits ([audit-2026-12-30.md](audit-2026-12-30.md)), compressed into two weeks. Items marked **done** are in v0.1.0. The v0.2 work is further down.

## Week 1: protect the money

| Day | Work | Acceptance | Status |
|---|---|---|---|
| 1 | Cells, SKU costs, cash windows and channel caps in SQLite; contribution-guard | Every cell has a contribution ceiling computed from SKU cost | done |
| 2 | Order webhook with HMAC and dedupe; append-only ledger; refunds, partial refunds, commission | Replaying the same purchases and refunds twice changes no totals | done |
| 3 | Freshness interlock; exposure at four levels; budget guard; proposal expiry; kill switch; emergency stop | Simulated stale feeds and overspend cannot trigger an unsafe action | done |
| 4 | Zernio adapter (read, pause, resume), CSV import, demo adapter; verify after change | A pause is executed once and verified on re-read | done (Zernio budget body unconfirmed) |
| 5 | Delivery, search and tracking checks from Madison's catalogue, rescaled to CPA caps | Each planted problem in the demo data is found | done |
| 6 | Checkout probe: load the page, check price and pack, run a test purchase and refund on a schedule | Two failures five minutes apart pause the linked cells | next |
| 7 | Purchase reconciliation and offline conversion uploads of net-of-refund profit | Every paid order acknowledged by its network within 24 h, or explained | check done, uploads next |

## Week 2: decide better

| Day | Work | Acceptance | Status |
|---|---|---|---|
| 8 | Gamma-Poisson kill and scale on matured spend; kill table; "can't know" gate | Decisions tab shows probability and dollars to the next decision | done |
| 9 | Partners and creators in the ledger; collision holds; channel rollup on one scale | Every attributed order counted once financially | done |
| 10 | Experiment memory with similar-failure warning | Re-adding a killed test warns before storing | done |
| 11 | Allocator (Thompson sampling, ≤20% move, 10% reserve) | Recommendations only; no code path executes them | done |
| 12 | Cheap model routing with a daily budget; brief built from ledger numbers; writing skills | Model text with a new number is rejected | done |
| 13 | Decision replay; alert labelling (true / false) | Replay reports false pauses and missed losses | done |
| 14 | Package: Dockerfile, fly.toml example, MCP, docs, demo data | Fresh clone runs the demo in under five minutes | done |

## v0.2: penny campaigns at scale (done)

From the second audit ([audit-round-2.md](audit-round-2.md)). Every item below is in v0.2.0 and has tests.

| Work | Acceptance | Status |
|---|---|---|
| 28 audited money, safety and scale bugs | Each one has a regression test | done |
| Empirical-Bayes pooling across package, country, network and angle | A new cell starts from its groups' record | done |
| Portfolio false-discovery control for kill and scale | Expected share of wrong kills ≤ 5%, wrong scales ≤ 10% | done |
| Constrained Thompson allocator, $5 to $50 per cell | Never above caps, floors respected, never above the budget; 50,000 cells in 0.3 s | done |
| Campaign factory: templates, pairwise selection, stable ids, dedupe, names and UTMs, sharding | Re-running a template never doubles a campaign | done |
| Manifests with hash-bound approval; paused, verify, canary 5% / 25% / 100%, retire | No stage without a person quoting the hash, 24 h apart, halts on errors | done |
| Priority job queue with rate-limit lanes | A launch can never delay a pause | done |
| Finding roll-ups and decision groups | 20,000 findings become a few cards | done |
| Incremental facts, grouped reads, 50,000-cell benchmark, storage interface | Rebuild equals incremental; timings in [scale.md](scale.md) | done |
| Model helpers with a cache and cost targets per campaign | No model output on the money path; fallbacks without a key | done |
| Role tokens, MCP approval off by default, refuse public serving without tokens | A spoofed actor header has no effect | done |

## Next

1. **Real campaign creation** through Zernio and the direct network APIs (only the demo adapter creates campaigns today), and confirmed Zernio budget writes.
2. **Verified network limits.** Replace the demo placeholders in `network_limits` with values checked against each network's docs, with dates.
3. **Checkout probe**: an hourly page and price test, plus a scheduled real purchase and refund.
4. **Offline conversion uploads** of net profit to Google (GCLID), Microsoft (MSCLKID) and Meta (CAPI).
5. **Dirty-cell scheduler**: evaluate only cells with new data or a due decision, so a 50,000-cell sweep takes seconds instead of 20 to 30 s.
6. **Vectorise refund-spike and bayes-kill**, the two slowest checks at scale.
7. **Group effects for cells with no spend** in the allocator (today they use the base prior).
8. **Store interface in the sweep**, then Postgres for state and ClickHouse or DuckDB for facts ([scale.md](scale.md)).
9. **Load and fault harness**: injected 429s, timeouts and stale feeds at 50,000 cells.
10. **Workspaces** for several brands in one install.
11. **Lag curves** per channel, **hourly search terms** from the APIs, and **Litestream** backups.

Still left out on purpose: automatic budget increases and a full Madison UI fork. Moodison now generates campaign variants, but only from your own templates and always paused, behind a person. If you want an agent that writes and ships creative for you, Madison is the better friend for that.
