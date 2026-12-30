# The campaign factory

A penny campaign spends $5 to $50 a day and aims at one narrow slice: one package, one country, one moment, one audience, one language, one creative angle, on one network. The factory turns a short template into hundreds or thousands of these, and puts every one of them through the same safety kernel as a hand-built campaign.

Nothing in the factory spends money by itself. Campaigns are created paused, and every release stage needs a person who quotes the batch's manifest hash.

```
template ─▶ enumerate ─▶ filter ─▶ pairwise select ─▶ ids + dedupe ─▶ names + UTMs ─▶ shard
        ─▶ manifest (sha256) ─▶ approve (quote the hash) ─▶ create paused ─▶ verify
        ─▶ canary 5% ─▶ 25% ─▶ 100% ─▶ live ─▶ retire
```

Code: `moodison/factory.py` (generation and lifecycle), `moodison/jobs.py` (the rate-limited queue). CLI: `moodison factory draft --template t.toml`, `moodison factory show --batch <id>`, `moodison factory approve --batch <id> --hash <manifest hash>`. API: `POST /api/factory/batches`, `GET /api/batches/{id}`, `POST /api/batches/{id}/approve|verify|advance` (each with `manifest_hash`).

## Templates

A template is TOML or JSON. Every axis is a list of levels; networks are a list too.

```toml
id = "canada-family"
version = 1
networks = ["google", "meta"]
daily_budget = 5.0          # per campaign, before the network minimum is applied
cpa_cap = 18.0
max_cells = 120             # this batch, at most (factory.max_cells_per_batch caps it too)

[axes]
package  = ["ca4", "ca5"]
country  = ["US", "CA"]
moment   = ["xmas", "spring-break"]
audience = ["family", "couples"]
language = ["en", "fr"]
angle    = ["value", "no-roaming-bill", "one-esim-four-phones"]

[[exclude]]                 # drop every combination that matches all keys of a rule
country  = "US"
language = "fr"

[copy]                      # {axis} placeholders are filled per cell
headline = "{package} eSIM for {audience} trips to {country}"
```

Templates are versioned in the `templates` table. A change to the axes is a new version, and a new version gives new cell ids.

## Generation and explosion control

Six axes of four levels on five networks is already 20,480 combinations, and most of them are not worth a campaign. The factory keeps the count under control in four steps.

0. **Dedupe first.** Combinations whose fingerprint (below) matches a factory cell that is not retired or failed are dropped before anything else.
1. **Enumerate.** It takes the full product of the axes and networks. Above `max_enumerate` (200,000) it draws a stratified random sample instead, with a fixed seed so the same template gives the same sample.
2. **Filter.** It drops combinations that match an `exclude` rule.
3. **Pairwise selection.** A greedy pick: each new cell is the one that covers the most (axis level, axis level) pairs not yet covered. A few dozen cells then cover every pair of levels, so pooling (see [statistics.md](statistics.md)) can learn each package, country, network and angle effect quickly. Two limits apply. No angle may take more than `max(max_angle_share, 1.5 / number of angles)` of the batch once it has 10 cells. At most `max_angles_per_slot` (3) angles may share one auction slot, meaning the same network, package, country, moment, audience and language. This step is vectorised with numpy.
4. **Batch size.** It stops at `max_cells` or `max_cells_per_batch` (200), whichever is lower.

## Identity and dedupe

- **Cell id**: `c` plus 12 base32 characters of sha256 over the template id, the version, the axes and the network. The same inputs always give the same id, so a re-run never doubles a campaign.
- **Fingerprint**: sha256 over the network and the axis levels in lower case, unique in `factory_cells`. Two templates that produce the same auction target produce one campaign.
- **Near-duplicate copy**: rendered copy is compared with 3-word shingles. A cell whose copy has a Jaccard similarity of `shingle_jaccard` (0.8) or more to a cell already in its slot is dropped.

## Names and UTMs

```
MO|<net>|<package>|<CC>|<moment>|<audience>|<lang>|<angle>|v<version>|<cell id>
```

A name is at most 120 characters. When it runs long, the longest part is trimmed, never the cell id, so `cells.cell_from_name` can always read the id back. Orders still join on the platform campaign id through `campaign_map`; the name is only a label.

UTMs: `utm_source` is the network, `utm_medium` is `cpc` for search and `paid_social` otherwise, `utm_campaign` is the name, `utm_content` is the angle and `utm_term` is the cell id.

## Network constraints and sharding

`network_limits` holds, per network: min and max daily budget, max campaigns per account, learning days and events, operations per day, requests per second, the structure, and `verified_at` with its source. Approval is refused when the limits for one of the batch's networks are missing or older than `limits_max_age_days` (30). The demo values are placeholders. Check each network's current documentation and record `verified_at` before a real launch.

- A campaign's daily budget is the template's `daily_budget`, raised to the allocator floor ($5). A cell whose budget is still below the network's `min_daily` is left out (`below_network_min`), because a penny campaign that cannot run at a penny is not one.
- `ad_accounts` lists each account's `max_active`. A cell goes to an account by a hash of its id. If that account would pass `account_fill` (80%) of its limit, the cell goes to the least-full account instead. When every account is full, the cell is left out (`no_account`). The draft report and the audit entry count every skip by reason.

## Manifests and approval

A batch is stored with an immutable manifest that lists every cell (id, network, account, name, axes, daily budget, CPA cap, UTMs, rendered copy, fingerprint), the total daily budget, the worst-case daily spend (each budget × the network's overdelivery) and the canary plan. `manifest_hash` is sha256 over the canonical JSON.

To approve, a person quotes the hash they read. If the stored manifest no longer matches its hash, or the quoted hash is different, the approval is refused. The approval records the actor taken from their API token, which needs the approver role.

The demo seeds one draft batch, `canada-family-winter`: 48 cells with a worst case of $451.25 a day.

## Lifecycle

| State | What happens | Who |
|---|---|---|
| draft | built, waiting for review | factory |
| approved | hash quoted by an approver | person |
| created_paused | each cell created **paused** through a `create` job; `campaign_map` (source `factory`) and a `cells` row (daily cap 2x budget) written | queue |
| verified | each campaign re-read: it exists, it is paused and its budget matches the manifest | person starts it |
| canary | stage 1: `max(5, ceil(5% × n))` cells resumed, chosen in hash order | person quotes the hash |
| canary | stage 2: 25%, at least `stage_hours` (24) after stage 1 | person quotes the hash |
| live | stage 3: 100%, at least 24 h after stage 2 | person quotes the hash |
| retiring, retired | paused and marked retired, with a reason | person, or a retire proposal |

Each resume goes through `safety.propose` (kind `performance`, check `factory`) and `safety.approve`, with the batch approver as the actor. Window, channel and cell caps, fail-closed rules and reservations all apply. A cell that would break a cap stays paused and the stage report lists it.

**Halts.** Before each stage, the release stops (state `halted`) when:

- more than 2% of creations failed;
- more than 5% of the batch's campaigns are disapproved;
- the cash window's exposure has reached 80% of its cap.

**Learning phase.** For `learning_days` after `live_at`, performance budget changes on a factory campaign are blocked, so the network's learning is not reset by a kill or scale rule. Safety cuts and pauses still pass.

**Retire.** `retire_candidates` lists live cells with no impressions for `retire_no_delivery_days` (14). Retiring pauses them and frees account room.

## The job queue

Every network call the factory makes (and the safety sweep, when it runs through the queue) is a job with an idempotency key. Jobs run in priority order:

| Priority | Kind |
|---|---|
| 0 | stop (pause, emergency) |
| 1 | verify |
| 2 | cut (budget down) |
| 3 | read |
| 4 | create, resume, launch |

Each account's request budget is split into lanes: safety 20%, read 30%, launch 50%. Safety jobs may borrow from the other lanes; launches never borrow from safety. Buckets refill on clock time. A network's `RetryAfter` pushes `not_before` out. Workers lease a job for `lease_seconds` (120), so a crashed worker's job is picked up again. Failures back off exponentially from 5 s. A job is marked failed after `max_attempts` (6), and the batch's halt checks count it.

## Model help

`moodison/ai.py` can suggest angles, localise copy and triage search terms through Runware, with a cache and a cost target per campaign. See the README and [scale.md](scale.md). It never sets a budget, picks a cell or approves anything. Without a model key it falls back to rules.
