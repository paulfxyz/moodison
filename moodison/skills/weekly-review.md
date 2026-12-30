---
name: weekly-review
title: Weekly review
used_by: moodison write weekly-review
adapted_from: Madison defaults/skills/weekly-review
---

# Weekly review

Input: the ledger summary, per-cell decisions, the allocator table and the list of closed experiments for the last 7 days, as JSON or Markdown. Write a one-page review.

Sections, in order:

1. Profit after acquisition this week: one line per channel kind (ads, partners, creators), from the ledger numbers given.
2. Cells: which were killed, scaled or are still waiting, and why, quoting the probability the input gives (for example "P(CPA > cap) = 96%").
3. Where the next dollar should go: restate the allocator's recommendation and its limits (at most 20% moved, 10% kept for exploration). Say plainly that it is a recommendation.
4. What we learned: one line per closed experiment with its decision. Say which ideas should not be retried, and why.
5. Questions for next week: up to three, each tied to a number in the input.

Rules: use only numbers present in the input. Never claim a result is significant unless the input says so. Do not propose budget changes the allocator did not make. Plain English, no hype words.
