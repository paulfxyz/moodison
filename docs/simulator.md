# What-if simulator

Before you approve tomorrow's budgets, `moodison simulate` asks a simple question: if we run this plan for the next four weeks, what range of outcomes should we expect, and how does it compare with leaving the budgets as they are?

It never changes anything. It reads the same posterior that drives kill and scale decisions, plays the plan forward many times, and reports the spread. Code: `moodison/simulate.py`. Settings live under `simulate`.

## What it samples

For each of `paths` (1,000) futures, over `horizon_days` (28) days:

1. **Sales rate per cell.** θ is drawn from the cell's pooled posterior, Gamma(shape, rate) ([statistics.md](statistics.md)), and multiplied by a shared market factor drawn from Gamma(m, m), where m is `market_shape` (50). The market factor has mean 1 and an SD of about 14%. It makes good and bad weeks hit every cell at once, which is what makes a portfolio risky.
2. **Delivery.** Each day, spend is the budget times N(1, `delivery_sd` 0.15), clipped to [0, overdelivery]. On a share `overdelivery_day_p` (5%) of days a cell delivers at its network's full overdelivery factor (2.0, or 1.75 for Meta).
3. **The guard.** Spend is clipped at each cell's daily cap and at what its total cap has left. It is then scaled down to what the channel and cash-window caps allow, just as the safety kernel would stop it.
4. **Sales.** Poisson(θ × market × spend / cap).
5. **Refunds.** Binomial(sales, `refund_rate` 4%). A refund loses the contribution and also costs `refund_cost_share` (50%) of it, because the eSIM was already issued.
6. **Reporting lag.** Sales from the last P90-lag days are not yet reported at the horizon. The output shows both the observed figure (what the ledger would show on the last day) and the final one.

Both arms use the same draws: the same θ, market factor and delivery noise (common random numbers). The difference between the arms is therefore mostly the plan, not luck.

## What it reports

For the status quo and for the plan:

| Field | Meaning |
|---|---|
| `contribution` | P5, P50, P95 and mean of contribution after ads over the horizon, with the guard in place |
| `observed_at_horizon` | The same, counting only sales already reported on the last day |
| `spend` | Spend percentiles |
| `p_cap_breach` | P(guard steps in): the share of paths where the plan, left alone, would have crossed some cap on some day |
| `p_by_cap` | The same, broken down by cell daily cap, cell total cap, channel cap and cash window |
| `first_cap_hit` | The cap most often hit first |

And for the comparison:

| Field | Meaning |
|---|---|
| `difference` | Percentiles of plan minus status quo, path by path |
| `p_plan_better` | P(plan > status quo) |
| `regret_of_plan` | E[max(status quo − plan, 0)]: what the plan is expected to give up in the paths where it loses |
| `regret_of_status_quo` | The same the other way round |

Over 28 days the lifetime (total) caps of penny cells are almost always reached. A $5-a-day cell with a $140 total cap reaches it in 28 days. So expect P(guard steps in) near 100% for long horizons, and read `p_by_cap` to see which cap it was. A high share on the cell daily cap means budgets sit close to the daily caps, so overdelivery days get clipped. That is the guard working, not a bug, but it does cost a little delivery.

## Using it

```bash
moodison simulate                          # tomorrow's allocator plan vs today's budgets
moodison simulate --budget 50              # the allocator's plan at $50/day in total
moodison simulate --plan plan.json         # your own plan: {"A01": 12.0, "A02": 5.0, ...}
moodison simulate --horizon 14 --paths 2000 --seed 7 --json
```

Example output on the Nimbus Roam demo (`moodison simulate --paths 600`):

```
status quo $33.00/day  contribution after ads P5 -$330.29  P50 -$32.42  P95 $353.94  P(guard steps in) 100%  first: cell daily cap
plan       $9.00/day  contribution after ads P5 -$28.23  P50 $167.32  P95 $438.93  P(guard steps in) 100%  first: cell total cap
P(plan beats status quo) 85%; expected regret of the plan $15.44 over 28 days (600 paths).
```

The plan spends far less, mostly because it drops cells that are likely to lose money, and it wins in 85% of the futures. When it loses, it loses about $15 on average.

The API has the same thing: `GET /api/simulate?budget=&horizon=&paths=&seed=` and `POST /api/simulate` with `{"plan": {...}, "horizon": 28, "paths": 1000}`. Paths are capped at 5,000 over the API. The dashboard's What-if tab shows the allocator plan against the status quo.

## Limits

- The model is only as good as the posterior. If the calibration certificate ([statistics.md](statistics.md#self-calibration-v03)) says kill errors run above the promise, treat the bands as too narrow.
- Cells do not interact. Two cells that bid in the same auction are simulated as independent apart from the shared market factor.
- Budgets are held fixed for the whole horizon: no kills, scale steps or factory releases happen inside the simulation.
- Cost: paths × cells × days. Above `max_matrix` (20 million) the number of paths is reduced automatically, with at least 50.
