# Checks

Moodison runs 28 checks on every sweep. Most are ported from Madison's catalogue (`docs/user/check-defaults.md` in [zernio-dev/madison](https://github.com/zernio-dev/madison)) and rescaled for budgets of $5 to $50 a day. Where Madison uses fixed money floors, Moodison usually measures in **CPA caps**: a search term that spent $3 with no sale says almost nothing; one that spent a whole cap says something.

Every default below lives in `moodison/config.py` and can be changed in the Settings tab or with `PATCH /api/settings`. Unknown keys are refused.

## How a check becomes a change

1. A check returns findings with a severity: `critical`, `warning` or `info`.
2. **Hysteresis.** A new finding is `pending` until it is seen on 2 sweeps in a row (`hysteresis.confirm_hits`). It resolves after 2 sweeps without it (`hysteresis.clear_misses`). Financial checks at critical severity skip the wait and open at once.
3. **Freshness.** Each check names the feeds it reads (`spend`, `orders`, `lp`, `search_terms`). If one of them is stale the check is UNKNOWN: it raises nothing and resolves nothing.
4. **Proposals.** Some findings carry a proposal (pause, set budget). The proposal is staged with a before/after diff and waits for a person, unless automation is on for that check. See [safety.md](safety.md).
5. **Dismissals snooze.** Dismissing a finding hides it for 24 hours. It comes back after that, or at once if its severity rises. Findings are updated in place, so their id and label survive.
6. **Roll-ups.** At portfolio scale the open findings are grouped into a handful of decision cards (`moodison/rollup.py`, the Portfolio tab). Findings are bucketed by check, proposed action and severity. Inside a bucket, Moodison looks for a slice of one or two dimensions (package, country, network, angle, moment, audience, language) that explains it: at least 5 cells, covering at least 60% of that slice's cells, and at least 3x more common there than overall. What no slice explains stays as one bucket card when it is big enough, otherwise it is listed as "unclustered". Cap-critical findings (exposure-guard, data-freshness, tracking-break, purchase-reconciliation) always get their own card. There are at most 10 cards plus one overflow card. A card is approved by quoting its hash, and each child change still goes through the safety kernel.

Columns in each table: **Feeds** read, **Financial** (critical findings skip hysteresis), **Action** (what a finding leads to: `alert` only, a staged `pause` or `budget` change, a suggested `negative` or `exclusion` to add by hand, or a commission `hold`).

## Delivery

### spend-pace
| Feeds | Financial | Action |
|---|---|---|
| spend | yes | pause at 2x budget |

Expected spend at this hour = daily budget x share of the local day passed.

- Critical, with a pause proposal: spent today ≥ `budget_multiple` (2.0) x the daily budget.
- Warning (critical from `critical_high` 2.2): spent ≥ `open_high` (1.6) x expected, when expected ≥ `min_expected` ($5).
- Warning: after midday, spent ≤ `open_low` (0.4) x expected (underdelivery).

Google may spend up to twice a daily budget on one day, which is why the hard line sits at 2x.

### zero-delivery
| Feeds | Financial | Action |
|---|---|---|
| spend | no | alert |

Critical when an active campaign had at least `min_day_impressions` (400) yesterday and its impressions have not moved for `window_hours` (3) today. Check disapprovals, billing and budget.

### status-flip
| Feeds | Financial | Action |
|---|---|---|
| spend | no | alert |

Info when a campaign's status differs between the last two snapshots. It tells you someone, or some automation, changed it.

### cpc-blowout
| Feeds | Financial | Action |
|---|---|---|
| spend | yes | pause |

Between the last two snapshots: spend ≥ `min_hour_spend` ($10) and cost per click ≥ `ratio` (5) x the campaign's 28-day average CPC (needs `min_baseline_clicks` 20). Critical, with a pause proposal.

### cpc-drift
| Feeds | Financial | Action |
|---|---|---|
| spend | no | alert |

Yesterday's CPC against the 28-day average, when yesterday's spend ≥ $15. Warning at 2x, critical at 3x.

### frequency
| Feeds | Financial | Action |
|---|---|---|
| spend | no | alert |

7-day impressions / 7-day reach on Meta, Reddit and TikTok. Warning above 2.5 (Meta) or 3.0 (others). Refresh the creative or widen the audience.

### budget-limited
| Feeds | Financial | Action |
|---|---|---|
| spend | no | alert |

Average search impression share lost over 7 days. Lost to budget ≥ 50% is reported **only when the cell makes money after ads**; at small budgets, lost share on a losing cell is not money on the table. Lost to rank ≥ 50% is always reported, with a reminder not to bid above the affordable CPC.

### moment-ended
| Feeds | Financial | Action |
|---|---|---|
| none | no | pause |

New in v0.3. A cell built for a moment (from the `moments` table) whose moment has ended, and that still has active campaigns. Warning, with a pause proposal for those campaigns; the nightly run marks the cell `retiring`. A moment for one country only matches cells in that country. See [statistics.md](statistics.md#moments-v03).

## Search

### search-term-waste
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | negative |

Over 28 days, terms with no conversion and spend ≥ `spend_caps` (1.0) x the cell's CPA cap. The top 5 per campaign are listed. Review them, then add negatives.

### keyword-waste
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | alert (pause by hand) |

Enabled keywords with no conversion and spend ≥ 1.5 caps (warning) or ≥ 4 caps (critical).

### negative-conflict
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | alert |

A negative keyword that blocks a keyword you bid on, in the same campaign or account scope. Matching follows Google and Microsoft negative semantics: exact = the same words in the same order; phrase = the words appear in order, next to each other; broad = all the words appear in any order. Negatives do not match close variants.

### off-brand
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | negative |

Terms over 28 days with no conversion that contain a phrase from the list, which starts with: free wifi, free sim, free esim, free data, free internet, hack, crack, jailbreak, pocket wifi, wifi rental, job, jobs. Flagged from the first click: the intent is clearly wrong. Edit the list in Settings.

Since v0.3 the list has no bare "free": many eSIM offers say "4th line free", and people who search for that do buy.

### term-cpc-outlier
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | alert |

Over 7 days, terms with spend ≥ $5 whose CPC ≥ max($2, 5 x the campaign's average CPC).

### negative-mining
| Feeds | Financial | Action |
|---|---|---|
| search_terms | no | negative |

New in v0.3 (`moodison/negatives.py`). It finds words and short phrases that show up far more often in searches that wasted money than in searches that sold, and proposes them as a shared negative list per network.

1. Over `days` (56), break each search term into n-grams of 1 to `max_n` (3) words.
2. Per network and n-gram, a 2×2 table: clicks on non-converting terms that contain it (\(a\)) out of all non-converting clicks (\(A\)), and clicks on converting terms that contain it (\(b\)) out of all converting clicks (\(B\)). With a prior of 0.5 in each cell:

\[
\text{log-odds} = \log\frac{a + 0.5}{A - a + 0.5} - \log\frac{b + 0.5}{B - b + 0.5}, \qquad z = \frac{\text{log-odds}}{\sqrt{\sum 1/(\cdot + 0.5)}}
\]

3. One-sided p-value from \(z\), Benjamini-Hochberg q-values across all candidates, and keep those with q ≤ `q` (0.10) and at least `min_clicks` (30) wasted clicks. N-grams carried by exactly the same wasted terms count as one hypothesis, and the longest is kept ("store near me" rather than "near me").
4. **Long-tail guard.** An n-gram that appears in any converting search term, on any network, is never proposed: "free" in "japan esim 4th line free" stays safe. An n-gram that would block an enabled keyword under phrase-match negative rules is held back too. Both show up in `moodison negatives` with the reason.

Info finding, one per network. The proposals land in `negative_proposals` for review; you add them to a shared list by hand.

### geo-leak
| Feeds | Financial | Action |
|---|---|---|
| spend | no | exclusion |

Over 7 days, spend outside the cell's intended countries, or on display, audience network or partner placements. Warning when the leak is ≥ $5 and more than 10% of the campaign's spend. Add an exclusion or use "presence" location targeting.

## Money

### contribution-guard
| Feeds | Financial | Action |
|---|---|---|
| spend, orders | yes | pause |

Two tests per cell:

1. **Can one order pay for the cap?** Contribution before ads = list price − SKU cost − (list price x 2.9% + $0.30). If it is ≤ 0: critical, do not launch. If the cap is above `cap_share_of_contribution` (60%) of it: warning, with a suggested cap. Example (the fictional demo shop): a Canada 4-line bundle at $82.00 with a $52.00 cost leaves $27.32 after fees, so an $18 cap is 66% of it; the suggested cap is $16.39.
2. **Realised loss.** With at least `min_sales` (3) sales, if contribution − spend < −`loss_caps` (1.0) x cap: critical, with a pause proposal.

### exposure-guard
| Feeds | Financial | Action |
|---|---|---|
| spend | yes | pause or budget cut |

Cash at risk is computed at four levels: cell-day, cell total, channel within the cash window, and the whole window.

\[
\text{exposure} = \text{reported spend} + \text{reporting lag} + \text{still possible today}
\]

- Reporting lag = today's spend rate per hour x `lag_hours` (3), capped at what is still possible.
- Still possible today = max(overdelivery x daily budget − spent today, 0). Overdelivery comes from `exposure-guard.overdelivery`: 2.0 for Google, Microsoft, Reddit and TikTok, 1.75 for Meta, and 2.0 for any other network.
- Reserved = increases already approved but not yet seen on a fresh read.
- A paused campaign keeps its lag estimate, since spend made before the pause may not be reported yet.

Warning at `warn` (80%) of the cap. Critical at `stop` (95%):

- If the money is (nearly) spent, or the level is above cell-day: a pause proposal.
- If it is not spent yet, at any level: **every** campaign under that cap is cut fairly. The headroom \(H = \text{cap} - \text{spent} - \text{lag} - \text{reserved}\) is shared in proportion to what each campaign could still spend:

\[
b_i' = \min\!\left(b_i,\ \frac{\text{spent}_i + \text{lag}_i + H \cdot \text{poss}_i / \sum \text{poss}}{\text{od}_i}\right)
\]

  Since v0.3 the headroom subtracts the amounts reserved by approved increases, so a cut leaves no room above the cap. A budget is never raised, and new budgets are rounded down to the cent. A campaign whose new budget is under `min_budget` ($1) is paused instead. The finding carries one change per campaign.

These proposals are `safety` kind: they may run on stale data, because cutting spend is always safe.

### bayes-kill
| Feeds | Financial | Action |
|---|---|---|
| spend, orders | yes | pause |

Kill and scale read one shared decision, `Ctx.decide`, which the Decisions tab also shows. Both count **ad-attributed sales only**: partner and organic orders tagged with a cell do not count. With portfolio pooling on (the default), the decision comes from the pooled posterior with portfolio false-discovery control: kill when the cell is in the FDR-selected set (q = 5%), or **budget exhausted** after `bayes-kill.financial_stop_caps` (3) caps of matured spend with no ad sale. That is a money stop, counted as its own family and not against kill q. With pooling off, the single-cell rule below applies. See [statistics.md](statistics.md).

v0.3: cells with no active campaign are `inactive` and get no card. Each kill card prices its regret, the profit a full stop is expected to give up over 14 days if the cell is actually fine. With `bayes-kill.trickle.enabled`, a kill whose regret is larger than the loss of a $0.50/day trickle (and the trickle loss is under $2) proposes a budget cut to the trickle instead of a pause. When the kill line cannot be reached within 50 more caps, a wait card says "the kill line is out of reach at this budget".

Single-cell rule: critical, with a pause proposal, when P(true CPA > cap) ≥ 95%, using **matured spend only** (clicks older than the P90 conversion lag). With zero sales the finding says how often a cell exactly at cap would show no sale at this spend, and asks you to check unmatched orders first. Warning (hold) when total spend reached the kill line but the recent clicks have not matured. Formulas in [statistics.md](statistics.md).

### bayes-scale
| Feeds | Financial | Action |
|---|---|---|
| spend, orders | no | alert |

Info, evidence only. Since v0.3 the allocator is the one writer of target budgets, so bayes-scale no longer stages its own +20%. In v0.2 the two could compound to +44% in one day. With pooling on, the cell must be in the FDR-selected scale set: q = 10%, at least 8 decayed matured ad sales, and 15% better than break-even. With pooling off: at least 8 ad sales and P(true CPA < cap) ≥ 90% using **all** spend. In both cases the cell must make a profit after ads on the same decayed basis, and matured contribution after ads over the last 28 days must be above zero (the recent-cash guard). The card shows lifetime and recent profit.

Each card carries a **loss contract** for the allocator's next step (+20%): the reserved risk R (2% of the weekly budget), the 1% expected shortfall of the step and the rollback trigger. See [safety.md](safety.md#loss-contracts-v03). Caps still apply: an increase that would break any cap is blocked. During a factory campaign's learning phase the proposal is blocked, because a budget edit would reset learning.

### cpc-affordability
| Feeds | Financial | Action |
|---|---|---|
| spend | no | pause |

Affordable CPC = cap x planning conversion rate (2% by default, per cell if set). With at least 10 clicks, warning when the average CPC > 1.5 x affordable. The finding gives the conversion rate the current CPC would need: CPC / cap. Critical, with a pause proposal, after 40 clicks with no sale.

### refund-spike
| Feeds | Financial | Action |
|---|---|---|
| orders | yes | pause |

Usually device compatibility or activation trouble for that destination. Since v0.3 it is a Beta-Binomial test against the package's own refund rate, which stops one refund in five young orders from pausing a cell:

1. Only orders older than the refund lag count (the P90 of purchase-to-refund hours from your own refunds, 72 h until there are 10, capped at 7 days so a burst of late refunds cannot hide itself). An order from this morning has not had time to be refunded.
2. The package rate leaves this cell out and is shrunk toward the shop-wide rate (also without this cell) with `prior_orders` (10) pseudo-orders, with a floor of 2%. A package that only this cell sells is compared with the shop.
3. With \(r\) refunds in \(n \ge 5\) matured orders over the last 7 days: rate ~ Beta(m·p + r, m·(1 − p) + n − r) with m = 10. Critical, with a pause proposal, when P(rate > 2 × package rate) ≥ 95%.

### partner-code-collision
| Feeds | Financial | Action |
|---|---|---|
| orders | no | hold |

Orders in the last 30 days claimed by both a paid click (click id or paid UTM medium) and a partner or creator code. The commission is held until you release or void it in the Ledger tab. Marketing credit goes to one channel by precedence (paid, partner, creator, organic). An order with no hold row reads as `absent`, never as held (v0.3).

### loss-contract
| Feeds | Financial | Action |
|---|---|---|
| spend, orders | yes | budget |

New in v0.3. Each allocator increase that was carried out opens a loss contract (`moodison/contracts.py`). Every sweep settles the open ones. When the step's share of matured profit after ads falls below −R, the finding is critical and stages a rollback to the old budget. When the contract period ends inside the limit, it closes with a receipt: predicted median and shortfall next to the realised figure. See [safety.md](safety.md#loss-contracts-v03).

## Tracking

### data-freshness
| Feeds | Financial | Action |
|---|---|---|
| none | yes | alert |

Critical for a spend or order feed that never synced, and for any feed older than its limit: 3 h for API feeds, 24 h for CSV, 15 minutes for the order webhook (send a heartbeat), 3 h for landing-page events. While a feed is stale, the checks that read it are UNKNOWN and no performance-based change can run.

### funnel-step-drop
| Feeds | Financial | Action |
|---|---|---|
| lp | no | alert |

Over 48 h per cell: warning when at least 40 visitors and fewer than 8% clicked the offer; critical when at least 12 offer clicks and fewer than 15% reached checkout (the checkout link or coupon may be broken).

### click-to-lp-loss
| Feeds | Financial | Action |
|---|---|---|
| spend, lp | no | exclusion |

Over 24 h per cell and network, with at least 20 clicks: loss = 1 − page requests / platform clicks. Warning above 35% loss on search or 50% on social; critical when fewer than 20% of clicks arrive. Consent refusals cause some loss, so the limits are loose.

### purchase-reconciliation
| Feeds | Financial | Action |
|---|---|---|
| orders | yes | hold |

- Critical: checkout orders older than 15 minutes that never reached the webhook. Sales are undercounted, so kill decisions are unsafe.
- Critical: paid-click orders older than 24 h that the ad network never acknowledged as an offline conversion. Freeze scaling until fixed.
- Warning: with at least 10 such orders, a match rate under 90%.
- Info: a network claims more than 1.5x the sales Moodison recorded. Moodison decides on recorded sales only.

### tracking-break
| Feeds | Financial | Action |
|---|---|---|
| spend, lp | yes | alert |

Critical when there are at least 30 ad clicks today and no tracked landing-page visit with a UTM source in 24 h. The tracker or the UTM tags are broken.
