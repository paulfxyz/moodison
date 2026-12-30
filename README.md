<p align="center">
  <img src="docs/img/hero.svg" alt="The word Madison glows, bursts into confetti and becomes Moodison, whose two o's are a pair of smiling eyes" width="720">
</p>

<p align="center">
  <a href="https://github.com/paulfxyz/moodison/actions/workflows/tests.yml"><img src="https://github.com/paulfxyz/moodison/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/version-0.3.0-2f9e77" alt="Version 0.3.0">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-Apache--2.0-blue" alt="Apache-2.0 licence"></a>
  <img src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&amp;logoColor=white" alt="Python 3.12">
  <img src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&amp;logoColor=white" alt="FastAPI">
  <img src="https://img.shields.io/badge/SQLite-003B57?logo=sqlite&amp;logoColor=white" alt="SQLite">
  <img src="https://img.shields.io/badge/tests-183%20passing-2f9e77" alt="183 tests">
  <img src="https://img.shields.io/badge/benchmark-50%2C000%20cells-f5a623" alt="Benchmarked on 50,000 cells">
  <br>
  <img src="https://img.shields.io/badge/budget-%245%E2%80%9350%20a%20day%20per%20campaign-f5a623" alt="$5 to $50 a day per campaign">
  <img src="https://img.shields.io/badge/automation-off%20by%20default-555" alt="Automation off by default">
  <img src="https://img.shields.io/badge/models-via%20Runware-8a63d2" alt="Models via Runware">
  <a href="https://github.com/zernio-dev/madison"><img src="https://img.shields.io/badge/best%20friend-Madison-e05d9c" alt="Best friend: Madison"></a>
  <img src="https://img.shields.io/badge/mood-%F0%9F%99%82%20cheerful-2f9e77" alt="Mood: cheerful">
</p>

<h3 align="center">Madison keeps the ads in check. Moodison keeps the mood (and the margins) up.</h3>

<p align="center">
  An open, friendly companion to <a href="https://github.com/zernio-dev/madison">Madison</a> that tries to improve it,<br>
  rewritten as a small Python product for people who spend $5 to $50 a day on ads.
</p>

---

**Moodison** answers one question every morning: **which acquisition dollar made profit, and where should the next dollar go?**

It is a SQLite-first, contribution-margin-native acquisition OS for small budgets. Paid ads, pay-on-sale partners and creators sit in one ledger and compete for the same dollar. Every number it shows comes from orders, not from ad-platform pixels. Every decision comes with a probability, and every change goes through a hard safety kernel that a language model cannot talk its way around.

Moodison and Madison are best friends, not rivals. Madison (by [Zernio](https://zernio.com), Apache-2.0) is the polished agent with a chat, a monitoring page and a large skills library. Moodison borrowed its check catalogue, its approval pattern and its company-brain idea, then went small and money-first. **Zernio and Madison folks: please borrow anything back.** Same licence, no strings, and we would be happy to see any of it upstream.

<p align="center">
  <img src="docs/img/dashboard.png" alt="The Moodison dashboard on its Portfolio tab: decision groups, a campaign batch awaiting approval and the cell allocator plan, with tabs for findings, approvals, ledger, decisions, allocator, what-if, experiments, settings and the audit log" width="100%">
</p>

**Contents:** [Why penny campaigns](#why-penny-campaigns) · [What each friend is good at](#what-each-friend-is-good-at) · [Penny campaigns at scale](#penny-campaigns-at-scale) · [New in v0.3](#new-in-v03) · [How the factory works](#how-the-factory-works) · [A morning with Moodison](#a-morning-with-moodison) · [How a decision is made](#how-a-decision-is-made) · [Quick start](#quick-start) · [Architecture](#architecture) · [Safety model](#safety-model) · [Checks](#checks) · [FAQ](#faq) · [Roadmap](#roadmap) · [Contributing](#contributing)

## Why penny campaigns

Big campaigns hide their losers. A $2,000-a-day campaign that targets "travel eSIM" in ten countries can be profitable on average while half its money goes to people who never buy. A penny campaign does the opposite: one package, one country, one moment, one angle, on one network, for $5 to $50 a day. Each one is cheap to try and cheap to stop, and it answers a clear question: does this exact slice pay?

The catch is that one penny campaign proves almost nothing. Three sales or zero sales on $40 is mostly luck. Moodison exists to run many of them together, read them as one portfolio, and only move money when the evidence is real. It is the bookkeeper, the statistician and the safety officer, so the people running the ads can stay cheerful.

## What each friend is good at

There are good tools in this space. Here is an honest map of where each one shines, so you can pick the right friend for the job. Descriptions of the paid tools follow the three model audits in [docs/audit-2026-12-30.md](docs/audit-2026-12-30.md); check their sites for current features and prices.

| | Good at | Moodison's angle |
|---|---|---|
| **Madison** (open source, Zernio) | Chat with your Google and Meta accounts, a monitoring page, a wide library of skills, one-command self-hosting | Same open spirit; adds order-level profit, partner and creator economics, and small-sample statistics |
| **Sprites** | Moving budget across channels | Moves money on contribution margin, at most 20% a week, recommendations only |
| **AdAmigo** | Optimising on revenue, with memory of past work | Revenue after COGS, fees, refunds and commissions; experiment memory warns before repeating a failure |
| **Synter** | Spend controls | Caps at four levels (cell-day, cell total, channel, cash window) counting reporting lag and what can still be spent today |
| **Madgicx** | Automation for Meta advertisers | Automation is off by default; when on, only named checks may act, and the kill switch always wins |
| **Optmyzr** | Mature rule libraries for search accounts | A smaller rule set tuned for budgets of a few dollars a day, plus a replay to test rules on past data |

What only Moodison tries to do in one small package:

1. **A profit ledger.** Append-only order events give contribution per order after COGS, discounts, payment fees, refunds and commission. A refund claws back the commission and keeps the cost of an eSIM that was already issued.
2. **Statistical honesty.** Each cell shows kill, wait or scale, with the probability and the dollars needed before the next decision. It also tells you when a test is too expensive to resolve. Going from a 2% to a 3% conversion rate takes 3,826 clicks per arm; at $0.50 a click that is $3,826 for one test.
3. **Partners and creators as channels.** A comparison site on 22% commission and a creator on a $120 flat fee are ranked next to Google Ads on profit per acquisition dollar. When a paid click and a partner code claim the same order, the commission is held for you to decide.
4. **A safety kernel outside the model.** Staged diffs, approvals that expire, re-reads before execution, a data-freshness interlock, an emergency stop and a hash-chained audit log.

## Penny campaigns at scale

A penny campaign spends $5 to $50 a day and aims at one narrow slice: one package, one country, one moment, one audience, one language, one creative angle, on one network. One of them proves almost nothing. A few thousand of them, judged together on real order contribution, show which packages, countries, angles and networks pay. Since v0.2, Moodison is built to run them from 10 cells and $50 a day up to 50,000 cells and millions a day, across Google, Microsoft, Meta, Reddit and TikTok, next to partners and creators.

Running thousands of tiny campaigns changes the problem, so v0.2 adds:

1. **Pooling.** A new cell borrows strength from cells that share its package, country, network or angle, so it does not need several caps of spend before anything is known. This is empirical-Bayes Gamma-Poisson pooling, with formulas and defaults in [docs/statistics.md](docs/statistics.md).
2. **Portfolio-level error control.** At 50,000 cells a 5% error per cell would be 2,500 wrong calls. Kills and scale-ups are chosen so that the expected share of wrong ones stays under 5% and 10%. A hard money stop applies at 3 caps with no sale.
3. **A cell allocator.** Constrained Thompson sampling with a $5 floor and a $50 ceiling per cell, network and account caps, and an exploration reserve. It plans 50,000 cells in about 0.3 s. It recommends only; increases still need a person.
4. **The campaign factory.** It turns a short template into many paused campaigns behind one hash-bound approval (see below and [docs/factory.md](docs/factory.md)).
5. **Roll-ups.** 10,000 findings become a handful of decision cards, such as "pause 212 Reddit cells on the 'value' angle", each approved by quoting its hash.
6. **Speed.** Incremental facts and grouped reads keep a full sweep over 50,000 cells to tens of seconds on one SQLite file. A storage interface marks the path to Postgres and ClickHouse ([docs/scale.md](docs/scale.md)).
7. **Cheap model help.** Angle ideas, localisation and search-term triage through Runware, with a cache and a cost target per campaign. Models never touch the money logic.

Madison keeps the ads in check; Moodison keeps thousands of tiny ones cheerful (and the margins up).

## New in v0.3

v0.3 is about honest numbers and hostile days. A third audit by two models found 17 bugs (all fixed, each with a test; see [docs/audit-round-3.md](docs/audit-round-3.md)), and these features came out of it:

1. **Negative-keyword mining.** Words and phrases that are far more common in searches that wasted money than in searches that sold: n-gram log-odds, Benjamini-Hochberg FDR at q = 0.1, at least 30 wasted clicks. A phrase that appears in any converting search is never proposed, so "free" in "japan esim 4th line free" stays safe. The proposals form a shared negative list per network for you to review.
2. **Self-calibration.** Every night Moodison scores its own kill probabilities against what happened next (Brier score, log score and a calibration table). The morning brief carries a **calibration certificate**: the realised false-kill rate on holdouts next to the promised 5%.
3. **What-if simulator.** `moodison simulate` plays a budget plan forward over 1,000 sampled futures, with conversion lag, refunds, delivery noise and overdelivery days, and the guard in place. It reports P5/P50/P95 contribution, how often the guard has to step in, and the regret of the plan against the status quo ([docs/simulator.md](docs/simulator.md)).
4. **Moment calendar.** Holidays, ski weeks and school breaks per country. Moments are a pooling dimension, cells retire when their moment ends, and the factory drafts a batch 14 days before a moment starts.
5. **Priced regret on kill cards.** Each kill says what it may give up if the cell is actually fine. Optionally, when that is more than a $0.50/day keep-alive trickle would lose, the card offers the trickle instead of a pause.
6. **Loss contracts on scale cards.** Each scale step reserves a stated risk (2% of the weekly budget) and a rollback trigger before it runs. Afterwards a receipt puts what was predicted next to what happened.
7. **Adversary mode.** `moodison adversary` replays your rules against five hostile days in a sandbox: a webhook replay storm, 40% refund fraud, a partner cannibalising paid clicks, a 6-hour feed outage and 2× overdelivery. It gives a safety score and names the first cap that broke ([docs/adversary.md](docs/adversary.md)). Its first run found a real bug, now fixed.

The dashboard has a new **What-if** tab with the simulator, the calibration certificate, upcoming moments and mined negatives:

<p align="center">
  <img src="docs/img/whatif.png" alt="The What-if tab: the allocator plan against today's budgets with P5, P50 and P95 contribution, the calibration certificate, the moment calendar and a mined negative keyword" width="100%">
</p>

## How the factory works

```
template ─▶ enumerate ─▶ filter ─▶ pairwise select ─▶ ids + dedupe ─▶ names + UTMs ─▶ shard across accounts
        ─▶ manifest (sha256) ─▶ a person approves, quoting the hash ─▶ create PAUSED ─▶ verify
        ─▶ canary 5% ─▶ 25% ─▶ 100% (24 h apart, each quoting the hash) ─▶ live ─▶ retire
```

1. **Template.** List the levels of each axis (package, country, moment, audience, language, angle), the networks, a daily budget, a CPA cap and some exclusions in a short TOML or JSON file.
2. **Explosion control.** Moodison enumerates the combinations, using a stratified sample above 200,000, and drops the excluded ones. It then picks cells greedily so that every pair of axis levels is covered with few campaigns. No angle may crowd the batch, and no auction slot may get more than 3 angles. A batch has at most 200 cells.
3. **Identity.** Each cell id is a hash of the template, the version, the axes and the network, so a re-run never makes a second campaign. Campaigns that would compete in the same auction, or whose copy is a near-duplicate, are dropped.
4. **Names and UTMs** follow one pattern (`MO|m|ca4|US|spring-break|students|en|value|v1|c24xrmp35vomn`). Each cell goes to an ad account by hash, below 80% of the account's campaign limit, and network minimum budgets are respected.
5. **Manifest.** The whole batch, with every cell, budget, name and worst-case daily spend, is frozen and hashed. You approve the hash you read; if anything changed, the approval is refused.
6. **Release.** Campaigns are created paused, then verified. They go live in canary stages, and every resume passes the safety kernel's caps. The release halts on more than 2% creation errors, more than 5% disapprovals, or a cash window at 80% of its cap. Budget edits wait out each network's learning phase.
7. **Jobs.** Every network call is a job in a priority queue: stop > verify > cut > read > launch. Each account has rate-limit lanes, so a big launch can never delay an emergency pause.

```bash
moodison factory draft --template examples/template.toml   # prints the batch id and manifest hash
moodison factory show --batch b5b4a77b89a                   # read it
moodison factory approve --batch b5b4a77b89a --hash <manifest hash>
```

The demo seeds one draft batch, `canada-family-winter`: 48 cells and a worst case of $451.25 a day, waiting on the Portfolio tab.

## A morning with Moodison

1. **Overnight**, the scheduler syncs spend from the networks and orders from your shop webhook, then runs every check. Nothing changes in your ad accounts on its own: automation is off by default.
2. **At 8:00** the brief answers three questions in plain words: how much cash was at risk yesterday, which sources made contribution after every cost, and which decisions now have enough evidence. Every number in it comes from the ledger; the model only polishes the sentences and is not allowed to add a number.
3. **The Portfolio tab** shows a few decision cards instead of a wall of alerts, for example "cut 3 Google cells on the Alps angle: $41 at stake" or "scale A01: 97% likely under its cap". Each card says what it will change and why.
4. **You approve** the cards you agree with by quoting their hash. Moodison re-reads each campaign first; if anything moved since the proposal (a new sale, a budget edit) the change goes stale instead of running.
5. **The factory** can draft tomorrow's batch: new cells from your angle template, created paused, released to 5%, then 25%, then 100% of the batch as each stage passes its checks.
6. **Every action** lands in the hash-chained audit log. `moodison audit-verify` proves nobody edited it.

## How a decision is made

Take cell A03, with a $14 cost-per-sale cap.

- **On its own**, with a neutral prior, the posterior says "stop" at $28 with no sale, at $52.36 with one sale and at $74.20 with two (the kill table in [docs/statistics.md](docs/statistics.md)). One sale moves the bar a long way, which is why a single lucky or unlucky day never decides anything.
- **Pooling** then adjusts the prior. If cells that share A03's package, country, network or angle sell well, A03 starts optimistic and gets a little longer; if they sell poorly, it starts pessimistic and stops sooner. A brand-new cell is never blind.
- **Portfolio control** comes last. A cell that truly sells at exactly its cap still shows zero sales at 2× the cap about 13.5% of the time, so across hundreds of cells some "obvious losers" are just unlucky. Kills are chosen so that the expected share of wrong ones stays under 5%, and a 5% holdout of would-be kills keeps running to measure that error.
- **The card** says kill, wait or scale, shows the probability and, for wait, the dollars needed before the next decision. A kill stages a pause for a person to approve. Any cell that reaches 3× its cap with no sale is stopped regardless, as a money stop.
- **To scale**, a cell needs enough matured sales, a high probability of beating its cap and positive contribution after commissions. Increases always need a person.

## Quick start

```bash
git clone https://github.com/paulfxyz/moodison && cd moodison
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"

moodison --db demo.db seed          # synthetic demo: 6 cells, partners, a creator, planted problems, a draft batch
moodison --db demo.db sweep         # run every check, stage proposals
moodison --db demo.db brief         # the morning brief
moodison --db demo.db serve         # dashboard on http://127.0.0.1:8080
pytest                              # 182 tests (pytest -m slow adds the 50,000-cell benchmark)
```

Other commands:

```bash
moodison mde --p1 0.02 --p2 0.03 --cpc 0.5 --budget 1000   # can this A/B test be resolved?
moodison replay                                            # naive 2x rule vs Bayesian rule on past data
moodison import-csv spend examples/spend.csv                # spend rows from any network export
moodison import-csv search-terms examples/search_terms.csv
moodison write ad-copy brief.txt                            # a writing skill (needs RUNWARE_API_KEY)
moodison audit-verify                                       # check the audit log hash chain
moodison bench --cells 50000 --days 14                      # synthetic portfolio benchmark (own database)
moodison factory draft|show|approve                         # campaign batches, see above
moodison simulate [--budget 50 | --plan plan.json]         # what-if: plan vs status quo over 28 days
moodison adversary [--only overdelivery] [--strict]        # replay the rules against hostile days
moodison negatives                                         # mined negative keywords, with the guard's reasons
moodison moments list|add                                  # the moment calendar
moodison calibration                                       # the calibration certificate
MOODISON_API_TOKENS="alex:admin:<long token>" \
  moodison serve --host 0.0.0.0 --sweep-every 60            # public host: tokens required
```

Docker and Fly.io: `docker build -t moodison . && docker run -p 8080:8080 -v moodison:/data -e MOODISON_API_TOKENS="alex:admin:<long token>" moodison`. The container serves on `0.0.0.0`, so it refuses to start without tokens. For Fly, copy `fly.toml.example` to `fly.toml` and set secrets with `fly secrets set` (never in the file).

### Configuration

All optional. The demo runs with none of them. See `.env.example`.

| Variable | Purpose |
|---|---|
| `MOODISON_DB` | SQLite file (default `./moodison.db`) |
| `MOODISON_API_TOKENS` | `name:role:token,...` with roles `viewer`, `operator`, `approver`, `admin` (tokens of at least 16 characters). Required for a public host. The actor in the audit log comes from the token |
| `MOODISON_API_TOKEN` | Legacy: one admin token named "admin" |
| `MOODISON_MCP_APPROVE=1` | Let MCP clients with an approver token approve proposals (off by default) |
| `MOODISON_WEBHOOK_SECRET` | HMAC secret for `/webhooks/orders`; with no secret every webhook is refused |
| `ZERNIO_API_KEY` | Read campaigns and pause or resume them through the Zernio Ads API |
| `ZERNIO_BUDGET_WRITES=1` | Allow budget changes through Zernio (off until the request body is confirmed) |
| `RUNWARE_API_KEY` | Language models for the writing skills and brief polish; without it, Moodison runs on rules only |
| `MOODISON_BRAIN` | Your company brain file (default: `examples/company_brain.md`) |

## Architecture

```
               ┌──────────── adapters ────────────┐
  Zernio API ─▶│ zernio · csv · demo · webhook    │   (google_ads, microsoft_ads, meta, reddit: stubs)
  CSV export ─▶│ read campaigns, pause, resume,   │
  Shop orders ▶│ set budget, verify               │
               └───────────────┬──────────────────┘
                               ▼
  SQLite (WAL) ── ledger (append-only order events) ── freshness ── settings ── audit log (hash chain)
                               │
              ┌────────────────┼────────────────────┐
              ▼                ▼                    ▼
        checks/ (28)      stats + portfolio       allocator + cellalloc
        delivery, search, (pooling, FDR)          (Thompson, floors, caps)
        money, tracking        │                    │
              └──────▶ sweep ◀─┘                    │
                        │  findings (hysteresis) → proposals (staged)
                        ▼
                  rollup (decision groups) ── factory (batches, manifests) ── jobs (priority queue)
                        ▼
                  safety kernel ── reserve / approve / reconcile / kill switch / emergency stop
                        │
        ┌───────────────┼──────────────────┬─────────────┐
        ▼               ▼                  ▼             ▼
   FastAPI + dashboard  MCP (/mcp)     CLI `moodison`   brief + skills (models write words, never numbers)
```

One process, one SQLite file, no Postgres, no Node. The code is about 8,500 lines of Python in `moodison/`.

| Module | What it does |
|---|---|
| `ledger.py` | Order events, attribution with precedence and collision holds, contribution per order, cell and channel rollups |
| `stats.py` | Gamma-Poisson CPA posteriors, the kill table, Beta conversion rates, sample size and minimum detectable effect |
| `checks/` | 28 checks in four groups; see [docs/checks.md](docs/checks.md) |
| `safety.py` | Exposure, budget caps, proposals, approval with every guard, kill switch, emergency stop, audit chain |
| `sweep.py` | Runs the checks, applies hysteresis, stages proposals, records the run |
| `facts.py` | Incremental `order_facts` and `cell_day`, kept current from change triggers |
| `portfolio.py` | Empirical-Bayes pooling across similar cells and portfolio false-discovery control for kill and scale |
| `cellalloc.py` | Constrained Thompson-sampling allocator across cells: floors, ceilings, group caps, exploration |
| `allocator.py` | The channel view: ads, partners and creators by Thompson sampling on profit per acquisition dollar |
| `factory.py` | Campaign factory: templates, selection, ids, dedupe, names, sharding, manifests, canary release, retirement |
| `jobs.py` | Priority job queue with rate-limit lanes, leases and retries |
| `rollup.py` | Turns thousands of findings into a few decision groups with hash-bound approval |
| `store.py` | Storage interface, the path to Postgres and ClickHouse |
| `ai.py` | Angle ideas, localisation and search-term triage, cached, with cost targets per campaign |
| `bench.py` | The synthetic 50,000-cell benchmark |
| `negatives.py` | Negative-keyword mining: n-gram log-odds, BH-FDR, the long-tail guard |
| `calibration.py` | Weekly snapshots, resolution, Brier and log scores, the calibration certificate |
| `simulate.py` | The what-if simulator |
| `moments.py` | The moment calendar: retirement and drafts |
| `contracts.py` | Loss contracts for scale steps, settlement and receipts |
| `adversary.py` | Adversary mode: hostile scenarios in a sandbox, safety score |
| `memory.py` | Experiment memory; warns before a test that looks like a past failure |
| `replay.py` | Replays the kill rules over past data: false pauses, missed losses, profit impact |
| `brief.py` | The morning brief: cash risked, sources that made contribution, decisions with enough evidence |
| `llm.py`, `brain.py`, `skills/` | Cheap model routing with a daily budget and a number guard; the company brain; five writing skills |
| `api.py`, `static/` | JSON API, the signed order webhook, the dashboard |
| `mcp.py` | MCP tools: `list_findings`, `list_proposals`, `approve`, `reject`, `ledger_summary`, `decisions`, `mde`, `brief` |

## Safety model

Full detail in [docs/safety.md](docs/safety.md). In short:

1. **Rules decide, people approve.** Checks stage proposals with a before/after diff. Automation is off by default and can be turned on per check. The kill switch overrides everything.
2. **Proposals expire** after 30 minutes. Stale advice is not executed.
3. **Approval re-reads the campaign.** If its status or budget changed since the proposal, the proposal goes stale. A pause on a cell that made a new sale since the proposal goes stale too.
4. **Fresh data or nothing.** A stale spend or order feed makes the checks that read it UNKNOWN: they raise nothing, resolve nothing, and no performance-based change may run.
5. **Caps only bite on increases.** A budget increase or resume that would push any cap level over its limit is blocked, and so is one with no cash window or cell cap (fail closed). Cuts and pauses are always allowed.
6. **Execute once.** The cap check, an atomic claim and a budget reservation happen in one transaction, so two approvals cannot spend the same headroom. An idempotency key means a double click cannot pause twice. A timeout is "unknown" until a fresh read settles it.
7. **People approve, by role.** Tokens carry a role, and only approvers can approve. Batches and groups are approved by quoting their hash.
8. **Everything is logged** in an append-only table where each entry hashes the one before it. `moodison audit-verify` finds any edit.
9. **Models only write words.** Any model text containing a number that is not in the rules' text is thrown away.

## Checks

Twenty-eight checks, most ported from Madison's catalogue and scaled to budgets of $5 to $50 a day. Logic, formulas, defaults and actions for each are in [docs/checks.md](docs/checks.md).

- **Delivery:** spend-pace, zero-delivery, status-flip, cpc-blowout, cpc-drift, frequency, budget-limited, moment-ended
- **Search:** search-term-waste, keyword-waste, negative-conflict, off-brand, term-cpc-outlier, geo-leak, negative-mining
- **Money:** contribution-guard, exposure-guard, bayes-kill, bayes-scale, cpc-affordability, refund-spike, partner-code-collision, loss-contract
- **Tracking:** data-freshness, funnel-step-drop, click-to-lp-loss, purchase-reconciliation, tracking-break

The statistics behind kill and scale, with the kill table, are in [docs/statistics.md](docs/statistics.md).

## FAQ

**How do I know the probabilities are honest?** Read the calibration certificate in the brief. It compares the share of held-out kill candidates that turned out fine with the promised 5%. Until enough holdouts have resolved, it says so instead of guessing.

**Does Moodison spend my money by itself?** No. Automation is off by default. When you turn it on, only the checks you name may act, only to cut or pause, and the kill switch beats everything. Budget increases and resumes always need a person.

**Do I need Zernio?** No. The demo runs with no keys, and spend can come from CSV exports of any network. Zernio is the easiest way to read and pause campaigns on many networks with one key; direct network adapters are on the roadmap.

**What do the language models cost?** Very little, by design. Every money decision is plain Python. Models write briefs, ad copy, angle ideas and translations through Runware, with a cache and a daily model budget. Without a `RUNWARE_API_KEY`, Moodison runs on rules only.

**Can I use it for partners and creators without ads?** Yes. The ledger ranks pay-on-sale partners and creators on profit per order on their own or next to ads, and flags orders that two channels claim.

**Is it ready for production?** It is v0.3: the ledger, statistics, checks, safety kernel and factory are tested (182 tests plus a 50,000-cell benchmark), adversary mode scores the demo 100/100, but real campaign creation on live networks is not built yet, and network limits are placeholders. Treat it as a careful co-pilot, not an autopilot.

**Why the name?** Madison keeps the ads in check. Her best friend Moodison keeps the mood (and the margins) up. The two o's are eyes; they blink when nobody is looking.

## Contributing

Issues and pull requests are welcome, especially:

- direct adapters for Google Ads, Microsoft Advertising, Meta, Reddit and TikTok;
- verified network limits (minimum budgets, learning phases, account caps), with a source link;
- new checks, with the formula, a default and a test;
- translations of the dashboard.

Run `pytest` before opening a pull request. Keep money logic deterministic: models may write words, never numbers. And if you work on Madison, borrow anything you like; that is what friends are for.

## Roadmap

v0.3.0 adds honest numbers and hostile days on top of v0.2's penny campaigns at scale. The third audit and what changed are in [docs/audit-round-3.md](docs/audit-round-3.md). Next, in order (detail in [docs/roadmap.md](docs/roadmap.md), which also lists the larger ideas from the audit: geo switchbacks, LTV caps, an angle-embedding GP, mSPRT landing-page tests, auction heat, EVSI exploration and federated private priors):

1. Real campaign creation through Zernio and the direct network APIs (only the demo adapter creates campaigns today).
2. Network limits checked against each network's docs (the demo values are placeholders).
3. A checkout probe and offline conversion uploads of net-of-refund profit.
4. A dirty-cell scheduler and faster refund-spike and bayes-kill checks, for quicker sweeps at 50,000 cells.
5. The storage interface in the sweep, then Postgres and ClickHouse.

## Credits and licence

Moodison is derived from [Madison](https://github.com/zernio-dev/madison) by Zernio, licensed under Apache-2.0. See [NOTICE](NOTICE) for what was borrowed and what changed. "Madison" and "Zernio" are their owners' names; Moodison is an independent companion project and is not made or endorsed by Zernio.

Licensed under the [Apache License 2.0](LICENSE).
