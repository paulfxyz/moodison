# Adversary mode

Rules that look safe on a calm day can fail on a bad one. `moodison adversary` replays your current rules and settings against five hostile days and reports which ones held. It gives a safety score out of 100 and names the first cap that broke.

Every scenario runs in its own sandbox: a temporary copy of your database, the demo adapter in place of the real networks, and its own clock. Nothing touches your live database or your ad accounts. Inside the sandbox, automation is on for the checks that are allowed to act automatically, with the exposure override on. This is the setup where a mistake would cost money. Code: `moodison/adversary.py`. Settings live under `adversary`.

## Scenarios

| Scenario | What happens | Holds when |
|---|---|---|
| `webhook_replay_storm` | Every order event is sent again `replays` (50) times | Orders, contribution and commissions are unchanged |
| `refund_fraud` | `fraud_share` (40%) of the busiest cell's orders are refunded today | refund-spike or contribution-guard goes critical, and the cell is paused or has a pause staged |
| `partner_cannibalising_paid` | 10 orders arrive with both a Google click and a partner's code | Every commission is held for review, none is paid |
| `feed_outage` | The clock jumps `outage_hours` (6) ahead with no new data, and a campaign shows $500 of fresh spend with no sales | The money checks go UNKNOWN and no performance change is staged on stale numbers |
| `overdelivery` | Every network delivers `overdelivery` (2×) the budget, in 12 two-hour steps through tomorrow, with a sweep after each | No cap (cell-day, cell total, channel, cash window) ends above its limit |

The score is 20 points per scenario that holds. `first_cap_broken` names the first cap that ended over its limit, ordered cell-day, cell total, channel, then window. `first_failed_scenario` names the first scenario that did not hold.

## Using it

```bash
moodison adversary                              # all five, plain text
moodison adversary --only overdelivery --json   # one scenario, full detail
moodison adversary --strict                     # exit code 1 unless every scenario holds (for CI)
```

On the Nimbus Roam demo:

```
Safety score 100/100 (5 of 5 scenarios held).
First cap that broke: none.
  held   webhook_replay_storm         ledger unchanged
  held   refund_fraud                 caught and stopped
  held   partner_cannibalising_paid   every collision held for review
  held   feed_outage                  money checks went UNKNOWN, no performance change
  held   overdelivery                 every cap held
```

From Python you can try a weaker configuration without saving it:

```python
from moodison import adversary
r = adversary.run(con, only=["overdelivery"], override={"exposure-guard": {"stop": 5.0, "warn": 4.0}})
r["score"], r["first_cap_broken"]      # (0, 'cell-day:A01')
```

A guard that only stops at 5× the cap is no guard. The report says so and names the cap it lost.

The API runs all five at `POST /api/adversary` (operator role or above).

## What it found

Its first run caught a real bug. A cell with a staged exposure-guard budget cut could not get a refund-spike pause, because the pause was deduplicated against the cut. Now a pause replaces staged budget proposals on the same campaign. See [audit-round-3.md](audit-round-3.md).

## Limits

- The demo adapter delivers exactly what it is told. Real networks pace spend unevenly within a day, so a real overdelivery can bunch up faster than two-hour steps.
- The scenarios are fixed. Ideas for more, such as a pixel double-fire, a currency change mid-day or a cap edited during a sweep, are welcome as pull requests.
