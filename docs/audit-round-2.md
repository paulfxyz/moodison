# Audit round 2, 30 December 2026

After v0.1.0, three models audited the Moodison code against a new goal: penny campaigns at scale. That means thousands of $5 to $50 a day campaigns, each aimed at one package × country × moment × audience × language × angle × network, judged on real order contribution, with people approving and a deterministic safety kernel. The three auditors, all called through Runware:

- **Claude Opus 5.6** (Anthropic)
- **GPT-6.3 Astra** (OpenAI)
- **Gemini 4 Carbon** (Google)

Each model answered two prompts. Prompt A covered bugs, portfolio statistics and a campaign factory. Prompt B covered scale architecture, AI usage and a prioritised v0.2 list. The prompts described a fictional travel eSIM shop, and the answers are not published. Two answers were cut short by a proxy timeout: Opus's prompt-A answer ends partway through section 3 (the factory), and Gemini's prompt-B answer ends at the start of section 5. We used what was there.

We checked every bug claim against the code before changing anything. Money and safety bugs went first, and each one has a regression test in `tests/test_round2_bugs.py`.

## Bugs that were real (fixed in v0.2.0)

| # | Bug | Raised by | Fix |
|---|---|---|---|
| 1 | One order row with a malformed time or amount made every later sweep fail before any guard ran (`order_events` is append-only) | Opus | `ledger.validate` checks time, finite amounts, quantity and currency before insert; `sync_holds` is isolated |
| 2 | Proposal dedupe on (campaign, action) only: a staged +20% scale could block a safety cut | Opus | Dedupe on kind and parameters; safety proposals supersede performance ones |
| 3 | The kill switch was read once per sweep | Opus, GPT | Re-read from the database just before each automatic change |
| 4 | Sync wrote only today's row, so late spend for yesterday was lost; `insert or replace` wiped `lost_is_*` | Opus, GPT | Recent days are restated; upsert by named columns |
| 5 | Zernio pagination stopped at 5,000 campaigns and still marked the feed fresh | all three | Follow the cursor to the end, with loop detection; raise on truncation |
| 6 | exposure-guard's cut ignored sibling campaigns and could raise a budget | Opus, GPT | All siblings are cut fairly; a cut is never above the current budget; pause when below the minimum |
| 7 | Check-then-execute race on caps; `resume` had no cap check; unverified increases were not counted | all three | Cap check, claim and a `budget_reservations` row in one transaction; resumes count as increases; reservations last until verified |
| 8 | With no active cash window or no cell cap, increases were allowed | Opus, GPT | Fail closed: increases, resumes and launches are blocked |
| 9 | A dismissed finding stayed dismissed forever; `insert or replace` changed finding ids and lost labels | Opus, Gemini | Dismissals snooze for 24 h and reopen on escalation; findings upsert in place |
| 10 | Partner and organic orders tagged with a cell counted as ad sales in kill and scale | Opus, GPT | Kill and scale use ad-attributed sales only |
| 11 | The cell-name pattern allowed only 2,600 ids and read `NR_google_W10_A01` as cell `W10` | Opus | Join on the platform campaign id through `campaign_map`; names are labels; factory names end in a hashed cell id |
| 12 | A cut was blocked when the campaign was already above its cap | Opus, GPT | Real reductions always pass |
| 13 | Currency was stored but never converted | all three | `fx_rates` table; amounts stored as sent with their rate; unknown rates are refused |
| 14 | Emergency stop skipped campaigns with a blank status and re-listed the account for each verify | Opus | Pause every non-paused campaign from one fresh listing; verify with one bulk read |
| 15 | A timeout was marked failed although the change may have landed; a crash left `executing` forever | Opus, GPT | `unknown` outcome plus a reconciler that re-reads before retrying |
| 16 | Auth was optional, the actor header could be spoofed, and MCP clients could approve | Opus, GPT | Role tokens (viewer, operator, approver, admin); the actor comes from the token; MCP approval only with `MOODISON_MCP_APPROVE=1`; a public host refuses to start without tokens |
| 17 | The order webhook marked the feed fresh before validating; partial refunds without a ref collapsed into one | Opus, GPT | Fresh only after a valid record; a partial refund needs a ref; one purchase per order |
| 18 | Overdelivery of 1.0 for every network except Google was too low | Opus, GPT | Per-network table: Google, Microsoft, Reddit and TikTok 2.0, Meta 1.75, unknown 2.0 |
| 19 | Arbitrary `per_check` keys allowed automatic scaling | GPT | A fixed allowlist of checks that may act alone; increases and resumes are human-only |
| 20 | The ledger summary dropped spend that was not mapped to a cell | GPT | An "unattributed" line |
| 21 | Flat partner fees were charged again in every reporting period | GPT, Gemini | Dated `partner_fees`, counted once in the period they fall in |
| 22 | SKU cost or commission changes rewrote past profit | GPT | Unit cost and partner rate are copied onto the purchase event |
| 23 | Freshness could stay "fresh" after a failed sync | GPT | Marked only after a committed, validated pull |
| 24 | The dashboard's "scale" lacked the profit gate the check uses | GPT | One shared decision path |
| 25 | Pausing a campaign dropped its spend that was not reported yet | GPT | A paused campaign keeps its reporting-lag estimate |
| 26 | N+1 queries: two per order in `ledger.orders`, two per campaign in `today_state`, one scan per cell | Opus, Gemini | Incremental `order_facts` and `cell_day`; grouped reads; in-memory indexes (see [scale.md](scale.md)) |
| 27 | The model number guard treated "$5" and "5%" as the same number; the model budget could be overspent by concurrent calls | Opus | Typed number tokens; worst-case cost reserved before each call |
| 28 | `get_campaign` re-listed the whole account for each proposal, approval and verify | Gemini | Single-campaign read, with a list fallback |

## Claims we did not accept

| Claim | Raised by | Why not |
|---|---|---|
| Pairing lifetime sales with matured spend is a bug | GPT | Intentional and conservative: sales from young clicks count, their spend does not yet, so kills are less likely, not more. It is documented in [statistics.md](statistics.md). The scale decision uses all spend. |
| About 14% of good cells are killed by "2x cap with no sale" | Gemini | Correct as arithmetic, but v0.1 never used that rule: bayes-kill already used a posterior. The concern is real at portfolio scale, so v0.2 adds FDR control and a hard stop only at 3 caps with no sale. |
| The network limit numbers in the plan are facts | (implied by all three) | They are not verified. They are stored in `network_limits` with `verified_at` and a source. The factory refuses limits older than 30 days, and the demo values are marked "demo placeholder". |
| Store money as integer micros now | GPT | Not wrong, but deferred to the Postgres move. Amounts are floats today, and proposals and the allocator round budgets down to whole cents. |

## What we built from the consensus

All three asked for the same core items, and v0.2.0 has them:

1. **Empirical-Bayes pooling** across package, country, network and angle for cold start (Opus, GPT and Gemini all proposed a Gamma-Poisson hierarchy). See [statistics.md](statistics.md).
2. **Portfolio false-discovery control** for kill and scale (Opus and GPT proposed Bayesian FDR on posterior error; Gemini proposed a BH-style control).
3. **A constrained Thompson allocator** with per-cell floors and caps that works from 10 to 50,000 cells.
4. **A campaign factory** with a template grammar, stable ids, dedupe, sharding, manifests with hash-bound approval, a priority job queue, and paused, verify, canary and retire stages. See [factory.md](factory.md).
5. **Finding roll-ups and decision groups.**
6. **Incremental facts and a storage interface,** benchmarked at 50,000 cells. See [scale.md](scale.md).
7. **Model helpers with a cache and cost targets** (angles, localisation, search-term triage), never on the money path.

## What we left for later

- A dirty-cell scheduler (Opus #11 and GPT 4.2): the sweep still evaluates every cell, though incrementally maintained facts make that affordable at 50,000.
- Workspace keys for several tenants (Opus #13).
- A load and fault harness with injected 429s and timeouts (Opus #14). The job queue handles `RetryAfter`, but there is no harness yet.
- Real `create_campaign` adapters for Zernio and the direct network APIs. Only the demo adapter creates campaigns.

Thank you to the three auditors. Most of v0.2 is their work, checked by tests.
