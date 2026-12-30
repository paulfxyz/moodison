# Statistics

Small budgets mean few sales. A cell that spent $26 with no sale may be bad, or may be unlucky. Moodison's rule: **say how likely each answer is, and how many dollars it takes to know more.** All code is in `moodison/stats.py`, in pure Python with no SciPy.

## CPA: Gamma-Poisson

Treat sales as a Poisson process in dollars: a cell makes sales at a rate \(\lambda\) per dollar spent, and its true CPA is \(1/\lambda\).

Prior: about one sale per cap spent, worth one sale of evidence:

\[
\lambda \sim \text{Gamma}(\alpha_0 = 1,\ \beta_0 = \text{cap})
\]

After \(k\) sales on spend \(S\):

\[
\lambda \mid k, S \sim \text{Gamma}(\alpha_0 + k,\ \beta_0 + S)
\]

The true CPA is above the cap when \(\lambda < 1/\text{cap}\):

\[
P(\text{CPA} > \text{cap}) = P\!\left(\lambda < \tfrac{1}{\text{cap}}\right) = P_{\text{reg}}\!\left(\alpha_0 + k,\ \frac{\beta_0 + S}{\text{cap}}\right)
\]

where \(P_{\text{reg}}\) is the regularised lower incomplete gamma function. Both prior settings are in `stats.prior_sales` and `stats.prior_spend_caps`.

### The kill table

Spend, in multiples of the cap, at which \(P(\text{CPA} > \text{cap})\) reaches 95%:

| Sales so far | 0 | 1 | 2 | 3 | 4 |
|---|---|---|---|---|---|
| Kill at | **2.0x** | **3.74x** | **5.3x** | **6.75x** | **8.15x** |

For a $14 cap: kill at $28 with no sale, $52.36 with one sale, $74.20 with two.

With zero sales the formula is simple: \(P = 1 - e^{-(1 + m)}\) at \(m\) caps of spend, which reaches 95% at \(1 + m = \ln 20 \approx 3\), so \(m = 2\).

The same probabilities for a few spend levels:

| Sales \ spend | 1 cap | 2 caps | 3 caps | 4 caps | 6 caps | 8 caps |
|---|---|---|---|---|---|---|
| 0 | 86% | 95% | 98% | 99% | 100% | 100% |
| 1 | 59% | 80% | 91% | 96% | 99% | 100% |
| 2 | 32% | 58% | 76% | 88% | 97% | 99% |
| 3 | 14% | 35% | 57% | 74% | 92% | 98% |
| 4 | 5% | 19% | 37% | 56% | 83% | 95% |

### Why "2x cap with no sale" is not proof

A cell whose true CPA is exactly the cap still shows no sale after spend \(S\) with probability \(e^{-S/\text{cap}}\): 37% after one cap, 14% after two. A naive "kill at 2x" rule therefore pauses about one good-enough cell in seven. Moodison still stops at 2x with no sale (the money matters), but labels it a **financial stop, inconclusive**, and asks you to check unmatched orders and webhook delays first.

### Matured spend

Sales arrive after clicks. Moodison measures the P90 delay between click and purchase from your own orders (`ledger.lag_hours`; 24 h until there are 20 orders with click times). For decisions:

- **Kill** uses matured spend only (spend on clicks older than the lag) and every sale. This errs toward keeping a cell.
- **Scale** uses all spend. This errs toward not scaling.

If total spend has reached the kill line but matured spend has not, the decision is **hold**: keep the budget flat and decide after the lag.

### Decisions

| Decision | Rule |
|---|---|
| kill | \(P(\text{CPA} > \text{cap}) \ge 0.95\) on matured spend |
| scale | at least 8 sales and \(P(\text{CPA} < \text{cap}) \ge 0.90\) on all spend, and the cell makes money after ads |
| hold | spend reached the kill line, the recent clicks have not matured |
| wait | anything else; the dashboard shows the dollars of matured spend with no sale that would reach the kill line, and the sales needed to consider scaling |

Scale proposals raise the largest campaign's budget by 20%, subject to every cap.

## Conversion rate: Beta-Binomial

For landing-page and funnel questions, the conversion rate has a Beta prior worth 50 clicks at the 2% planning rate:

\[
p \sim \text{Beta}(1, 49) \quad\Rightarrow\quad p \mid s, n \sim \text{Beta}(1 + s,\ 49 + n - s)
\]

`p_cvr_above(threshold, s, n)` and `cvr_interval(s, n)` (90% by default) use it.

## Can this test be resolved?

Clicks per arm for a two-sided two-proportion z-test:

\[
n = \frac{\left(z_{1-\alpha/2}\sqrt{2\bar p(1-\bar p)} + z_{1-\beta}\sqrt{p_1(1-p_1) + p_2(1-p_2)}\right)^2}{(p_1 - p_2)^2}, \qquad \bar p = \frac{p_1 + p_2}{2}
\]

With \(\alpha = 0.05\) and 80% power, going from 2% to 3% takes **3,826 clicks per arm**. At $0.50 a click, two arms cost $3,826. With $1,000 left, the smallest lift you could detect is from 2% to 4.16%.

Moodison says **"unaffordable test"** instead of declaring a winner from noise. Try it: `moodison mde --p1 0.02 --p2 0.03 --cpc 0.5 --budget 1000`, the Decisions tab, or the `mde` MCP tool.

## Affordable CPC

\[
\text{affordable CPC} = \text{cap} \times \text{planning CVR}, \qquad \text{required CVR} = \frac{\text{CPC}}{\text{cap}}
\]

A $10 cap at 2% affords $0.20 a click. At $1.04 a click the cell needs a 10.4% conversion rate, which a cold landing page will not reach.

## Portfolio pooling (v0.2)

With thousands of penny campaigns, most cells have one or two sales. A flat prior per cell is either too slow (every cell needs several caps of spend) or too fast (one lucky sale looks like a winner). v0.2 lets each cell borrow strength from cells that share its package, country, network and angle. Code: `moodison/portfolio.py`; settings under `pooling`.

**Units.** \(\theta_i\) is the expected number of sales per cap of spend. \(\theta = 1\) means the true CPA equals the cap, and \(\theta < 1\) means it is above the cap.

\[
E_i = \frac{\text{decayed matured ad spend}_i}{\text{cap}_i}, \qquad k_i = \text{decayed ad-attributed sales}_i
\]

Partner and organic orders do not count in \(k_i\). Both sales and spend are weighted by age with a half-life of `half_life_days` (45), so old evidence fades at the same rate on both sides.

**Matured on both sides (v0.3).** \(k_i\) counts only sales from matured days, the same days that \(E_i\) counts. In v0.2 the fit counted sales from every day but exposure only from matured days, which pushed the pooled prior up. The kill check still sees every sale, including recent ones, because a recent sale is a reason to keep a cell, never a reason to stop it.

**Variance inflation (v0.3).** A decayed count is not an exact Poisson count: a sale with weight 0.5 carries less information than a whole one. Moodison scales both sides by the spend-weighted ratio

\[
\rho_i = \frac{\sum_d w_d^2\, \text{spend}_d}{\sum_d w_d\, \text{spend}_d} \in (0, 1]
\]

and uses \(\rho_i k_i\) and \(\rho_i E_i\) in the posterior. The mean is unchanged, the variance is larger, and kills are no longer overconfident on old data.

**Model.**

\[
k_i \mid \theta_i \sim \text{Poisson}(\theta_i E_i), \qquad \theta_i \sim \text{Gamma}\!\left(\kappa,\ \kappa / \mu_i\right)
\]

\[
\mu_i = b_0 \cdot \exp\!\left(u_{\text{package}} + u_{\text{country}} + u_{\text{network}} + u_{\text{angle}} + u_{\text{network}\times\text{angle}}\right)
\]

Each group effect \(e^{u}\) has a Gamma prior centred on 1 with strength \(a_d\) pseudo-sales. \(b_0\) has a prior centred on `base_rate` with strength `base_strength`. The effects are fitted by coordinate updates of the negative-binomial score equations:

\[
e^{u_g} \leftarrow \frac{a_d + \sum_{i \in g} w_i k_i}{a_d + \sum_{i \in g} w_i\, \mu_i^{(-g)} E_i}, \qquad w_i = \frac{\kappa}{\kappa + \mu_i E_i}
\]

where \(\mu_i^{(-g)}\) is the prior mean without the effect being updated. The updates stop when no effect moves by more than `tol` on the log scale, or after `max_iter` rounds.

**Posterior.**

\[
\theta_i \mid \text{data} \sim \text{Gamma}\!\left(\kappa + \rho_i k_i,\ \kappa/\mu_i + \rho_i E_i\right)
\]

A brand-new cell starts at \(\mu_i\), which is what its package, country, network and angle have shown elsewhere, with the weight of \(\kappa\) sales. A cell with many sales is driven by its own data.

**κ.** The default is 2. When the portfolio has at least `fit_min_cells` (30) cells and `fit_min_sales` (50) sales, κ is fitted by the method of moments, \(1/\kappa = \sum[(k_i - m_i)^2 - m_i] / \sum m_i^2\) with \(m_i = \mu_i E_i\), and clamped to [0.5, 8]. The effects are then refitted with the new κ. A small κ means cells differ a lot from their groups, so each trusts its own data sooner.

**Contribution per sale** for each cell is shrunk toward its package mean with `contribution_pseudo_orders` (5) pseudo-orders.

### Default hyperparameters

| Setting | Default | Meaning |
|---|---|---|
| `kappa` | 2.0 | Prior shape per cell (fitted when there is enough data) |
| `kappa_min`, `kappa_max` | 0.5, 8.0 | Clamp for the fitted κ |
| `fit_min_cells`, `fit_min_sales` | 30, 50 | Fit κ only above these |
| `base_rate` | 0.7 | Prior θ for a new portfolio: CPA 1.43x the cap, sceptical on purpose |
| `base_strength` | 10 | Pseudo-sales behind `base_rate` |
| `strength.package` | 8 | Pseudo-sales behind each package effect |
| `strength.country` | 6 | ... each country effect |
| `strength.network` | 6 | ... each network effect |
| `strength.angle` | 11 | ... each angle effect (angles are noisy, so shrink harder) |
| `strength.network_angle` | 25 | ... each network × angle interaction (shrunk hardest) |
| `half_life_days` | 45 | Age weighting for sales and spend |
| `contribution_pseudo_orders` | 5 | Shrinkage of contribution per sale toward the package |
| `max_iter`, `tol` | 50, 0.001 | Fit stopping rule |

## Portfolio false-discovery control (v0.2)

At 50,000 cells, a 5% per-cell error rate means 2,500 wrong decisions. v0.2 controls the share of wrong decisions across the portfolio instead (settings under `fdr`).

For each cell:

\[
\text{kill error}_i = P(\theta_i \ge 1 \mid \text{data}) \qquad \text{(the cell is actually fine)}
\]

\[
\text{scale error}_i = P(\theta_i \le t_i \mid \text{data, all spend}), \qquad t_i = (1 + \text{hurdle}) \cdot \max\!\left(1, \frac{\text{cap}_i}{c_i}\right)
\]

Candidates are the cells whose error is at most `max_error` and that have enough evidence. Kill candidates need at least `kill_min_exposure` caps of matured spend, and scale candidates need `scale_min_sales` sales. They are sorted by error, and Moodison takes the largest prefix whose posterior expected false-discovery proportion stays at or under \(q\). Decisions already made in the last `lookback_days` count against the same budget:

\[
\frac{\sum_{\text{past}} \text{error} + \sum_{\text{prefix}} \text{error}}{n_{\text{past}} + n_{\text{prefix}}} \le q
\]

| Setting | Kill | Scale |
|---|---|---|
| q (target share of wrong decisions) | 0.05 | 0.10 (scaling is reversible) |
| max_error per cell | 0.10 | 0.15 |
| Evidence needed | 1.5 caps of matured spend | 8 ad sales |
| Hurdle | | 0.15 (15% better than break-even) |
| Lookback | 28 days | 28 days |

**Actionable cells only (v0.3).** Cells whose campaigns are all paused, removed or retired still inform the fit, but they get decision `inactive`: no kill, no scale and no allocator money.

**Counting only what ran (v0.3).** A decision joins the rolling error budget only when it is carried out, by approval or by automation (`portfolio.mark_executed`). The lookback skips today's rows only, so a cell that is decided again tomorrow still carries yesterday's error.

**Hard stop.** `bayes-kill.financial_stop_caps` (3) caps of matured spend with no ad sale stops a cell regardless of the posterior. This is a money rule, not a statistical one, so it is its own family, `money_stop`, and does not use up the kill q. This setting has one home: it used to be duplicated under `fdr`.

**Holdout.** When a sweep has at least `holdout_min_candidates` (20) kill candidates, `holdout_share` (5%) of them stay at their floor budget instead of being paused. Their later sales measure the real false-kill rate. Since v0.3 the hash is salted with a `holdout_epoch_days` (14) epoch, and a cell is held out for at most `holdout_max_days` (14) days before it is decided. No cell is a permanent holdout. Expected false kills count only the kills that were carried out, and holdout spend is reported as the cost of the experiment (`fit.holdout_cost`).

**Scale on one time basis (v0.3).** The scale posterior, the minimum-sales gate and the profit gate all use the same decayed, matured numbers. On top of that there is a recent-cash guard: matured contribution after ads over the last `recent_cash_days` (28) must be above zero. The card shows lifetime and recent profit side by side. A cell that used to win and is losing now does not scale.

**Out of reach.** When a wait cell cannot reach the kill error within 50 caps of more spend, `dollars_to_next` is `None` and the card says "the kill line is out of reach at this budget". In v0.2 this case showed a large sentinel number.

bayes-kill and bayes-scale read these decisions through `Ctx.decide`. With pooling off (or a tiny portfolio) they fall back to the per-cell rules above.

## Cell allocator: constrained Thompson sampling (v0.2)

`moodison/cellalloc.py` answers "how much should each penny campaign get tomorrow?" for 10 to 50,000 cells, within a total daily budget \(B\). Settings are under `allocator`.

For each cell \(i\), one Thompson draw from the pooled posterior:

\[
\theta_i \sim \text{Gamma}(\text{shape}_i, \text{rate}_i), \qquad v_i = \frac{\theta_i\, c_i}{\text{cap}_i} - 1
\]

\(v_i\) is the profit per ad dollar for that draw. Bounds per cell:

\[
L_i = \max(\text{floor}, \text{network min daily}), \qquad U_i = \min\!\left(\text{ceiling},\ \frac{\text{cell daily cap}}{\text{overdelivery}},\ (1 + \text{step up}) \cdot \text{current budget}\right)
\]

The last term of \(U_i\) applies only to live cells. With the defaults, the floor is $5, the ceiling is $50 and the step up is 20%.

Steps:

1. **Admit** cells with \(v_i > 0\), best first, while their floors fit in 90% of the budget.
2. **Explore.** Up to `explore_share` (10%) of the budget funds thin cells (exposure under `explore_exposure`, 2 caps) at their floor, ordered by a second, optimistic draw. This is how a new cell gets its first few caps. Since v0.3 this is a hard limit: thin cells funded in step 4 also count as exploration and must fit in what is left of the reserve.
3. **Water-fill** the admitted cells: \(x_i = \text{clip}(\nu\, w_i, L_i, U_i)\) with \(w_i = \max(v_i, 0) + 10^{-6}\), where \(\nu\) is found by bisection so that \(\sum x_i\) equals the remaining budget.
4. **Fill floors.** If every admitted cell is at its ceiling, the remaining hopeful cells get their floor, best draw first. A hopeful cell has a positive draw or is still too thin to judge (thin cells only inside the exploration reserve). A cell whose draw says it loses money is never funded this way.
5. **Group caps.** Any network or ad account over its cap is scaled down toward its floors, and the weakest cells are dropped if even the floors do not fit.
6. **Round** down to whole cents, so the total never exceeds \(B\).

Whatever does not fit is reported as leftover. It is not forced onto cells. When even the floors of the admitted cells do not fit (\(B < \sum L_i\)), the water-fill funds the best prefix of whole floors that fits, never a partial floor below a network minimum. `check_invariants` re-checks the result after group caps and rounding and raises `AllocationError` if anything is off.

`cellalloc.plan` skips inactive, killed, budget-exhausted and paused cells, and cells with no positive contribution per sale, and lists each in `skipped` with the reason. A cell with no sales yet uses its SKU's contribution before ads, then its package mean, then the portfolio mean. In v0.2 it fell back to 1.5 × its cap, which made a zero-margin cell look profitable. The allocator is the only writer of target budgets. bayes-scale only supplies the evidence.

**Invariants (tested):** no cell above its \(U_i\); every funded cell at its \(L_i\) or above (less than one cent may be lost to rounding); infeasible cells get nothing; the total at or under \(B\), and close to \(B\) when good cells have room; group caps respected.

Each cell gets a role: exploit, explore, floor, idle or infeasible (when \(L_i > U_i\), for example a network minimum above the cell's cap). Moves of at least `stage_threshold` (10%) are staged as proposals. Increases still need a person, and every proposal goes through the safety kernel. The allocator only recommends.

At 50,000 cells a plan takes about 0.3 s (see [scale.md](scale.md)).

## Priced regret and the keep-alive trickle (v0.3)

A kill is a bet that a cell is bad. Each kill card now prices what the bet could cost if the cell is actually fine:

\[
\text{regret}_i = \mathbb{E}\!\left[(a_i \theta_i - 1)^+\right] \cdot b_i \cdot H, \qquad a_i = c_i / \text{cap}_i
\]

where \(b_i\) is the cell's daily budget and \(H\) is `bayes-kill.regret_horizon_days` (14). The expectation is exact for a Gamma posterior. This is the profit a full stop is expected to give up.

Optionally (`bayes-kill.trickle.enabled`, off by default), the card can offer a keep-alive trickle instead of a pause: keep the cell running at `daily_budget` ($0.50) to keep learning. The trickle's own expected loss is

\[
\text{trickle loss}_i = \mathbb{E}\!\left[(1 - a_i \theta_i)^+\right] \cdot \$0.50 \cdot H
\]

It is offered only when it is under `max_regret` ($2) and smaller than the regret of a full kill. In that case the proposal is a budget cut to the trickle instead of a pause. On the demo, A03 has a kill regret of $1.16 and a $0.50 trickle would lose $3.86, so a plain pause is the better deal and that is what the card proposes.

## Moments (v0.3)

A moment is a dated event such as winter holidays, a ski week or a school break, for one country or all of them (`moments` table: id, country, start, end, type, label, template). It shapes three things:

1. **Pooling.** `moment` is a grouping dimension like package or country (strength 8 pseudo-sales), so a new cell for a moment starts from how the same moment did elsewhere.
2. **Retirement.** When a moment ends, its cells are marked `retiring`, and the `moment-ended` check stages a pause for their active campaigns. A person still approves it.
3. **Drafts.** `moments.draft_days_before` (14) days before a moment with a template starts, the nightly run drafts a factory batch for it, restricted to that moment (and its country). The batch waits, paused, for approval like any other.

```bash
moodison moments list
moodison moments add --id spring-break --start 2027-03-20 --end 2027-04-04 --country US --template us-students
```

## Self-calibration (v0.3)

A probability is only useful if it is honest. Every night Moodison checks its own kill probabilities against what happened next (`moodison/calibration.py`, settings under `calibration`):

1. **Snapshot.** For each cell, at most once every 7 days, store P(the cell is fine) and the decision. Daily readings of the same cell are strongly correlated, so a weekly reading keeps one cell from dominating the score.
2. **Resolve.** A snapshot resolves once the cell has spent `resolve_caps` (3) more caps after it. The outcome is 1 (fine) when sales × cap ≥ spend over that later period, so the realised CPA was at or under the cap.
3. **Score.** The Brier score \(\frac{1}{n}\sum (p - o)^2\), the mean log score, and a table that bins snapshots by predicted P(fine) next to the observed share that turned out fine.

**Calibration certificate.** Holdouts are kill candidates that kept running, so their outcomes show the real false-kill rate. The certificate compares the share of resolved holdouts that turned out fine with the promised rate (`fdr.kill_q`, 5%), using a 90% Jeffreys interval:

- "not enough holdouts yet" with fewer than `min_resolved` (10);
- "within promise" when the interval's lower end is at or under 5%;
- "above promise" otherwise. Treat kills as too eager, and consider raising `kill_min_exposure` or lowering `kill_max_error`.

The certificate is in the morning brief, on the dashboard's What-if tab, and at `GET /api/calibration` and `moodison calibration`.

## What-if simulator (v0.3)

Forward simulation of a budget plan against the status quo over the posterior, with lag, refunds, delivery noise and overdelivery: see [simulator.md](simulator.md).

## Channel allocator (v0.1)

`allocator.recommend` (still used for the channel view) draws, 4,000 times, a profit per acquisition dollar for each channel (ads, partners, creators):

\[
v = \lambda \cdot c - 1, \qquad \lambda \sim \text{Gamma}(1 + \text{orders},\ \text{prior cost} + \text{cost}), \quad c \sim \mathcal{N}(\bar c, \sigma/\sqrt{n})
\]

where \(c\) is contribution per order before acquisition cost. The share of draws each channel wins is its P(best). The plan:

- 10% of the budget is kept for exploration, split evenly across budgeted channels (ads and creators).
- At most 20% of the budget moves in a week; money added to one channel comes out of another.
- A channel advised "cut budget" (P(profitable) ≤ 20%) never receives more; one advised "add budget" (≥ 80%) never loses.
- Pay-on-sale partners have no budget line. For them the advice is about commission rates and recruiting.

The output is a recommendation only. No code path executes it.

## Replay

`moodison replay` walks the daily spend and sales of each cell and applies two rules: naive (pause at 2x cap with no sale) and the Bayesian rule above. It reports pauses, false pauses (cells whose full-period CPA ended under the cap), missed losses and the profit impact of each pause. Run it before changing kill settings.
