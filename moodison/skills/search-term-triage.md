---
name: search-term-triage
title: Search-term triage
used_by: moodison write search-term-triage
adapted_from: Madison defaults/skills/keyword-audit
---

# Search-term triage

Input: search terms with clicks, spend and conversions for one campaign, the cell's CPA cap, the existing negatives, and the company brain.

Sort every term into one bucket:

- keep: matches what the cell sells, or has a sale.
- negative (exact): this exact term wastes money, related terms may still buy.
- negative (phrase): a word or phrase that marks people who will never buy (free, job, customer service, a competitor's support line, a country we do not serve).
- watch: not enough spend to judge (spent less than half the CPA cap with no sale).

Output a table: term, clicks, spend, conversions, bucket, one-line reason.

Then list the proposed negatives, and for each one check it against the keywords given: if a proposed negative would block a keyword we bid on, say so and drop it.

Rules: never propose negatives for terms with a sale. Use only numbers in the input. The rules engine has already flagged waste; you explain and group, you do not decide budgets.
