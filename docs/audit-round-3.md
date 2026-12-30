# Third audit (v0.2.0 → v0.3.0)

The third review of the code went to three models through Runware, using the same prompt: find the remaining bugs and statistical flaws, then propose the eight most useful new features and three surprising ideas.

- **Kimi K3.1 Pro** (Moonshot AI) answered in full.
- **Qwen4 Max** answered in full.
- **Grok 4.7** timed out on the code audit, so this round has two reviewers.

Thank you to both reviewers. The raw answers are not in the repository. This page summarises them and records what we checked and changed. Each fix has a regression test in `tests/test_round3_bugs.py`, and each new feature has tests in `tests/test_round3_features.py`.

## Bugs that were real (fixed in v0.3.0)

We reproduced every claim before fixing it. All of the claims below held up.

| # | Bug | Raised by | Fix |
|---|---|---|---|
| 1 | Decisions ran on inactive cells, and scale could target a paused campaign | Kimi | Paused, removed or retired cells are still used to fit the model but are not actionable. They get decision `inactive`, the allocator skips them and says why, and scale picks only active campaigns |
| 2 | Rolling FDR accounting: `_past` dropped every past decision on a cell still spending, so the same kill was charged again each day | Kimi, Qwen | `_past` excludes today's rows only. Only executed decisions are charged (`mark_executed` on approval or automatic run) |
| 3 | Hard money stops took up the statistical error budget | Kimi, Qwen | Money stops are their own family, `money_stop`, and do not count toward kill q |
| 4 | `waterfill` could spend more than the budget when B < sum(floors) | Kimi | It returns the best feasible prefix of whole floors. `check_invariants` asserts total ≤ B and every group ≤ its cap after group caps and rounding, and raises `AllocationError` otherwise |
| 5 | Exploration could spill past its reserve and was under-reported | Kimi | Thin cells funded after the main pass count as exploration and must fit in what is left of `explore_share × B` |
| 6 | Scale mixed time horizons (decayed exposure, lifetime sales and profit) | Kimi | One decayed, matured basis for the posterior and gates, plus a 28-day recent-cash guard: matured contribution after ads over the last 28 days must be above zero. Cards show both lifetime and recent economics |
| 7 | The pooled prior was biased upward: sales were counted on all days, exposure only on matured days | Qwen | The fit uses matured sales `k` against matured exposure |
| 8 | Holdouts were permanent (hash of the cell only), and expected false kills counted holdouts that were never killed | Qwen | The hash is salted with a 14-day epoch, a cell is held out for at most 14 days, expected false kills count the executed subset only, and holdout spend is reported as experiment cost |
| 9 | A zero-contribution cell fell back to 1.5 × cap in `cellalloc.plan`, so it looked profitable | Qwen | A cell with no positive contribution per sale gets no allocator money and is listed as skipped. A cell with no sales of its own falls back to its SKU's contribution before ads, then the package mean, then the portfolio mean, and never to a multiple of the cap |
| 10 | `sibling_cut` ignored reserved headroom | Qwen | Headroom subtracts the amounts reserved by approved increases |
| 11 | Decayed counts were treated as exact Poisson counts, so kills were overconfident | Qwen | Variance inflation ρ = Σw²/Σw (spend-weighted) scales counts and exposure to an effective sample size |
| 12 | Two writers of target budgets (bayes-scale +20% and the allocator) could compound to +44% in a day | Qwen | The allocator is the only writer of target budgets. bayes-scale is evidence only and carries a loss contract |
| 13 | refund-spike: 1 refund in 5 young orders paused a cell | Qwen | Beta-Binomial against the package's refund rate, on orders older than the refund lag P90, critical when P(rate > 2 × package rate) ≥ 95% |
| 14 | partner-code-collision assumed a hold existed when there was no hold row | Qwen | A missing hold reads as `absent` |
| 15 | `_spend_to_kill` used a large sentinel number when the kill line was out of reach | Kimi | It returns `None`, and the card says "the kill line is out of reach at this budget" |
| 16 | `financial_stop_caps` lived in two places | Kimi | One source: `bayes-kill.financial_stop_caps` |
| 17 | The off-brand list included bare "free", but many offers say "4th line free" | Qwen | The list has phrases such as "free wifi", "free sim", "free esim", "pocket wifi". Bare "free" is gone |

### Found while building v0.3

These were not in the audit. The new tools found them, and they have tests too.

- **A staged safety cut blocked a performance pause.** The adversary mode's refund-fraud scenario showed that when a cell already had a staged budget cut from the exposure guard, the refund-spike pause was deduplicated away. Now a pause supersedes staged budget proposals on the same campaign.
- **refund-spike could never fire for a package only one cell sells.** With no other orders in the package, the Laplace-smoothed baseline was 1/2, so the threshold was 99%. The package rate is now shrunk toward the shop-wide rate with `prior_orders` pseudo-orders.
- **A burst of late refunds stretched the refund lag until it hid itself.** The refund lag P90 is now capped at `lag_hours_max` (7 days).
- **"$0.00 more" on wait cards.** The dollars to the next decision now take the larger of the spend still needed for the error to fall and the minimum matured exposure.

## Features adopted

Both reviewers suggested more than v0.3 could take. These are in v0.3.0 and have tests.

| Feature | Suggested by | Where |
|---|---|---|
| Negative-keyword mining with BH-FDR and a long-tail guard | Qwen | `negatives.py`, check `negative-mining`, [checks.md](checks.md#negative-mining) |
| Self-calibration and a calibration certificate | Kimi, Qwen | `calibration.py`, [statistics.md](statistics.md#self-calibration-v03) |
| What-if simulator | Kimi, Qwen | `simulate.py`, [simulator.md](simulator.md) |
| Moment calendar | Kimi, Qwen | `moments.py`, check `moment-ended`, [statistics.md](statistics.md#moments-v03) |
| Priced regret on kill cards, optional keep-alive trickle | Qwen | `portfolio.py`, [statistics.md](statistics.md#priced-regret-and-the-keep-alive-trickle-v03) |
| Loss contract on scale cards, with a receipt afterwards | Kimi | `contracts.py`, check `loss-contract`, [safety.md](safety.md#loss-contracts-v03) |
| Adversary mode | Qwen | `adversary.py`, [adversary.md](adversary.md) |

## Ideas for later

These are on the [roadmap](roadmap.md) and are not built yet: geo-incrementality switchbacks (both), LTV-based caps (both), an angle-embedding Gaussian process (both), landing-page tests with mSPRT (both), auction heat and bid elasticity (both), buying information by expected value of sample information (Kimi), and federated priors with differential privacy (both).
