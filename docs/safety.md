# Safety model

Moodison spends real money on your behalf only when you say so, and it keeps a record you can check. The safety kernel is ordinary Python in `moodison/safety.py`. No language model is in that path, so no prompt can switch it off.

## Principles

1. Rules decide, people approve.
2. A change that cuts spend is always allowed. A change that adds spend must pass every cap.
3. Old data must never look like healthy data.
4. Every change runs once, is verified, and is logged.

## Proposals

A check that wants a change stages a **proposal**: the action (`pause`, `resume`, `set_budget`), the campaign, a before/after diff, the reason, and a kind:

- `safety`: pauses and budget cuts from spend-pace, cpc-blowout and exposure-guard. They may run on stale data, since cutting spend is always safe.
- `performance`: kills from bayes-kill, contribution-guard, cpc-affordability and refund-spike, allocator moves, loss-contract rollbacks and moment-ended pauses. They need fresh spend and order feeds.

There is at most one staged proposal per campaign, action, kind and parameters. A safety proposal **supersedes** any staged performance proposal on the same campaign, so a pending scale-up can never block a cut. A pause **supersedes** any staged budget change on the same campaign, whatever its kind (v0.3). Before that, a staged exposure-guard cut could block a refund-spike pause; adversary mode found this ([adversary.md](adversary.md)).

**One writer of target budgets (v0.3).** Only the allocator stages budget increases. bayes-scale is evidence for the allocator and a loss contract for the step; it no longer stages its own +20%, so two increases cannot compound on the same day. Proposals **expire after 30 minutes** (`proposals.expiry_minutes`).

**Learning phase.** For `learning_days` after a factory campaign goes live (from `network_limits`), performance budget changes are blocked, because they would reset the network's learning. Safety cuts and pauses are never blocked.

## What approval does

`safety.approve` runs these steps in order. Any failure stops it.

1. The proposal exists, is still `staged`, and has not expired.
2. For automatic approval: the kill switch is off, automation is on, and automation is on for this check. The switches are **re-read from the database** at this moment, not taken from the start of the sweep.
3. For performance proposals: the spend and order feeds are fresh.
4. **Re-read the campaign** from the network. If it is gone, or its status or budget differs from the proposal's "before", the proposal goes `stale`: a person or another tool changed it, so review again.
5. For a performance pause: if the cell made a new sale since the proposal, it goes `stale`.
6. In **one write transaction**: check every cap again (cell-day, cell total, channel, window), counting reporting lag, what can still be spent today and every **reservation** held by other approved increases; claim the proposal (`staged` to `executing`); and insert a `budget_reservations` row for the increase. Two approvals can never spend the same headroom. A second click, a second tab or an agent racing a person gets "busy".
7. Execute, after the commit, with an idempotency key derived from the proposal. The demo adapter and the Zernio adapter both pass it on.
8. **Verify** on a fresh read. The result is `applied` when the network shows the expected state, `unverified` when it does not. The reservation is released only when a read shows the change.
9. If the network call times out or raises, the outcome is **`unknown`**, never `failed`: the change may have landed. `safety.reconcile` re-reads every `executing`, `unknown` and `unverified` proposal after `reconcile_after_minutes`, and marks it applied (the network shows the change) or failed (it shows the old state, safe to stage again). A crash mid-approval is settled the same way.

When an adapter cannot make a change (a CSV import, Zernio budget writes before they are confirmed), the proposal becomes `approved` with a "manual" note: apply it by hand.

## Caps

Caps are set per cash window (for example W1: $7,200 over 30 days), per channel within the window, and per cell (daily and total). Exposure at each level:

\[
\text{exposure} = \text{reported} + \text{lag estimate} + \text{still possible today}
\]

Networks may spend more than a daily budget in one day, so "still possible today" uses a per-network overdelivery multiple (`exposure-guard.overdelivery`):

| Network | Multiple |
|---|---|
| Google, Microsoft, Reddit, TikTok | 2.0 |
| Meta | 1.75 |
| Any other | 2.0 |

Google documents up to 2x and Meta up to 75% over. Check the others against current network docs. A paused campaign keeps its reporting-lag estimate: a pause stops new spend, not spend already made and not yet reported.

A budget increase or a resume is blocked when the new worst case, plus held reservations, would cross any cap. **Real reductions always pass**, even when the campaign is already above a cap.

**Fail closed.** An increase or a resume is also blocked when:

- no active cash window covers today (`safety.require_window`);
- the campaign is not mapped to a cell with a daily cap (`safety.require_cell_caps`);
- the budget is not a daily one;
- the campaign's currency differs from the base currency.

A cut is never blocked by these rules.

## Loss contracts (v0.3)

A scale step is a bet that a good cell stays good at a higher budget. Before you approve one, the card states how much the bet may lose, and afterwards Moodison checks whether it kept its word (`moodison/contracts.py`, settings under `bayes-scale`).

1. **Quote.** For raising a cell from \(b\) to \(b'\) per day for `contract_days` (7) days, draw θ from the cell's posterior (`draws` 4,000, seeded per cell). The extra profit per dollar is \(a\theta - 1\), with \(a\) = contribution per sale / cap. Scale it by the extra spend \((b' - b) \times 7\). The quote gives the median and the expected shortfall at `es_level` (1%), the mean of the worst 1% of draws.
2. **Reserved risk.** \(R\) = `risk_share` (2%) × the weekly budget of all active cells. The step is inside the contract when \(\text{ES}_{1\%} \ge -R\). When it is not, the quote also gives the largest safe budget.
3. **Rollback trigger.** Once the step runs, the contract is open. Every sweep, the `loss-contract` check estimates the step's share of matured profit after ads since the start, \((b' - b)/b'\) of the cell's profit. If that falls below \(-R\), the contract is `breached` and a rollback to \(b\) is staged for approval.
4. **Receipt.** When the contract period has matured, it closes as `kept` or `breached`, with a receipt that puts the predicted median and shortfall next to the realised figure, plus whether the result was inside the prediction band. Receipts are in the brief and at `GET /api/contracts`.

The contract measures Moodison as much as the cell. If receipts often land outside the band, the posterior is overconfident, and the calibration certificate should say the same.

## Data freshness

Each feed records its last good sync: spend (API 3 h, CSV 24 h), orders (webhook 15 minutes; send a heartbeat when there are no orders), landing-page events (3 h), search terms. A feed is marked fresh only after a validated, committed pull: an invalid webhook, a failed sync or a truncated listing (for example Zernio pagination that does not reach its end) leaves it stale. A failed read never writes zeros. One order row that cannot be read is refused at the door, so it cannot stop later sweeps. While a feed is stale:

- the checks that read it are UNKNOWN: they raise nothing new and resolve nothing;
- no performance proposal can execute;
- data-freshness raises a critical finding.

## Automation

Off by default. Settings:

```json
{"automation": {"enabled": false, "kill_switch": false,
                "per_check": {"exposure-guard": false, "bayes-kill": false, "spend-pace": false, "cpc-blowout": false},
                "exposure_override": false}}
```

Only a fixed allowlist of checks (`config.AUTO_CHECKS`) may ever act alone, and only with pauses and budget cuts. **Increases and resumes are human-only**, whatever the settings say; unknown `per_check` keys are ignored. `exposure_override` lets exposure-guard act even when automation is off; the kill switch still wins. Every automatic approval goes through the same steps as a human one.

## Kill switch and emergency stop

- **Kill switch** (header button, `POST /api/switches/kill` with `{"on": true}`): no automatic change at all. Staged proposals still wait for a person.
- **Emergency stop** (`POST /api/emergency-stop` with `{"confirm": true}`): engages the kill switch, takes **one fresh listing** of every campaign from the network, and pauses every one that is not paused (including blank or unknown statuses). It then verifies all of them with one bulk read. Failures are listed so you can pause them by hand.

The MCP endpoint cannot touch either switch, and cannot create proposals. By default an agent can only list what the rules staged. Approving through MCP needs both `MOODISON_MCP_APPROVE=1` and a token with the approver role.

## Batches and groups

Factory batches and roll-up groups are approved by **quoting their manifest hash**. The batch hash is sha256 over the canonical manifest of every cell, budget and name. The group hash covers every child change: proposal id, action, before and after. If anything changed since you read it, the hash differs and the approval is refused. Approving a group still runs each child through `safety.approve` one by one, so a group can never do what its children could not. Factory campaigns are created paused, and each canary stage needs a fresh approval, 24 h between stages and passing halt checks. See [factory.md](factory.md).

## Network writes at scale

Every network call made through the job queue has a priority: stop 0, verify 1, cut 2, read 3, then create, resume and launch at 4. Each ad account's request budget is split into lanes (safety 20%, read 30%, launch 50%). Safety jobs may borrow from the other lanes, and launches never take safety capacity, so a 5,000-campaign launch cannot delay an emergency pause.

## Audit log

Every proposal, approval, rejection, expiry, settings change, hold decision and switch is written to `audit_log`. SQLite triggers refuse `UPDATE` and `DELETE` on the table. Each entry stores

\[
h_i = \text{SHA-256}(h_{i-1} \,\|\, \text{canonical JSON of the entry})
\]

so editing or removing any entry breaks every hash after it. Check with `moodison audit-verify` or the Audit log tab.

## Secrets

Keys come from the environment or a key file and are never logged or stored in the database. The order webhook needs an HMAC-SHA256 signature over `timestamp.body` with `MOODISON_WEBHOOK_SECRET`, within 5 minutes; with no secret configured every webhook is refused. ## Who may do what

`MOODISON_API_TOKENS="name:role:token,..."` sets one token per person or agent, each at least 16 characters. The legacy `MOODISON_API_TOKEN` is one admin token named "admin".

| Role | May |
|---|---|
| viewer | read everything |
| operator | also run a sweep, dismiss or label findings, reject proposals, draft and verify batches, import CSVs, use MCP |
| approver | also approve proposals, batches, stages and groups, change settings, use the kill switch and the emergency stop |
| admin | everything |

The actor in the audit log comes from the token, never from a request header. With no token configured the API is open to the local machine only, and `moodison serve` refuses to start on a non-loopback host such as `0.0.0.0` (the Docker default) until tokens are set.

## Models

Language models write words, never numbers. The brief is built by rules; a model may only reword it, and any reworded text that contains a number not in the original is thrown away. The number guard compares typed tokens, so "$5" and "5%" are different numbers. Model spend has a daily budget (`llm.daily_budget_usd`, $1 by default). The worst-case cost of each call is reserved before it is made, so concurrent calls cannot overspend it. The scale helpers in `ai.py` also have cost targets per campaign. No model output sets a budget, pauses a campaign or decides a cell.
