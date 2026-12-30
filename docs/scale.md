# Running at scale

Moodison v0.2 is built to run from 10 penny campaigns to about 50,000 on one machine with one SQLite file. This page has the benchmark, what made it fast, and the path past one file.

## Benchmark

`moodison bench --cells 50000 --days 14` writes a synthetic portfolio to its own database, runs every stage and prints timings. Nothing touches your real database. The same run is a pytest marked `slow` (`pytest -m slow`).

Synthetic data: 50,000 cells over 14 days, which is 700,000 daily metric rows and 365,248 orders. The database is 643 MB. The machine was a shared sandbox VM.

| Stage | Time |
|---|---|
| Populate the synthetic data | 15.8 to 16.3 s |
| `facts.rebuild` (order facts and `cell_day`, from scratch, one-off) | 15.5 to 16.7 s |
| `facts.refresh` with nothing new | 0.001 s |
| `facts.refresh` after one new day | 1.6 to 1.7 s |
| `portfolio.analyse` (pooling fit, posteriors, FDR, for 50,006 cells) | 5.5 to 5.8 s |
| Allocator plan (Thompson draws, floors, caps, water-fill) | 0.27 to 0.28 s |
| `run_checks`, all 25 checks | 20.4 to 30.7 s |
| Roll-up of 20,000 findings | 1.3 s |

The ranges come from two runs on the same day. The checks raised 157,009 findings, and the roll-up turned 20,000 of them into 3 cards plus 3 unclustered findings. The portfolio fit gave κ = 2.06, 21,097 kills, 3,876 scales and 3,304 budget-exhausted stops, with 593 expected false kills. That is under the 5% FDR target, and the synthetic data is harsh on purpose.

The slowest checks at 50,000 cells are bayes-kill (4.9 s, which includes the pooling fit), refund-spike (4.2 s), exposure-guard (1.7 s), budget-limited (1.3 s) and purchase-reconciliation (1.2 s).

Before the index work, `run_checks` took 26 s at 8,000 cells. Afterwards it takes 3.0 s at 8,000 cells.

## What made it fast

1. **Incremental facts.** `order_facts` (one row per order, with contribution) and `cell_day` (one row per cell and date) are kept up to date from change triggers, so a sweep reads them instead of recomputing from `order_events`. A test checks that a rebuild and the incremental path give the same numbers.
2. **One grouped read per sweep.** `Ctx.all_numbers` reads every cell's totals in one `group by` over `cell_day`. In v0.1 each cell ran its own scan of all orders.
3. **In-memory indexes where the checks join.** `level_members` (cap level to its campaigns) and `Ctx.campaigns_of` (cell to campaigns) build their lookup once per sweep. In v0.1 they scanned every campaign for every cell, which was quadratic. Purchase reconciliation counts in one pass.
4. **Vectorised maths.** Pooling, FDR, the allocator and the factory's pairwise selection use numpy arrays, not Python loops over cells.
5. **Roll-ups before people.** Thousands of findings become a few cards, so the dashboard and the morning brief stay small.

## Storage interface

`moodison/store.py` defines a `Store` protocol with the reads and writes a portfolio-sized sweep needs: `cell_days`, `cell_totals`, `campaigns`, `put_daily_metrics` and `open_findings`. `SqliteStore` is the only implementation. Today the sweep, checks and portfolio code still call the SQLite connection directly. New code should use `Store`, and moving the hot paths onto it is the first step of the path below.

## Past one SQLite file

SQLite in WAL mode handles one writer and many readers well. It stops being the right tool when more than one worker writes at once (several sweep or queue workers), when history passes a few hundred million metric rows, or when you need a hot standby.

The plan is two stores behind the same protocol:

| Store | Holds | Why |
|---|---|---|
| **Postgres** | Campaigns, cells, proposals, budget reservations, batches, jobs, decision groups, settings, audit log | Transactions. The reservation-and-claim step in `safety.approve` needs `SELECT ... FOR UPDATE` once there is more than one writer. |
| **ClickHouse** (or DuckDB over Parquet for a single box) | `daily_metrics`, snapshots, `order_events`, search terms, and `cell_day` as a materialised view | Append-only facts, read in big grouped scans |

Money logic stays in Python and reads through `Store`, so the numbers do not depend on the database.

Until then, two cheaper steps help: Litestream for continuous backup of the SQLite file, and a separate read-only replica of the file for the dashboard.

## Known limits at 50,000 cells

- `run_checks` takes 20 to 31 s. refund-spike and bayes-kill could be vectorised further.
- The first `facts.rebuild` takes about 16 s. Later refreshes are incremental.
- The allocator gives cells with no spend the base prior, not their groups' effects.
