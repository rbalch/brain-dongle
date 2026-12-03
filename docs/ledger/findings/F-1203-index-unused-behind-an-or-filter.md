---
id: F-1203-index-unused-behind-an-or-filter
kind: finding
title: 'Index unused behind an OR filter'
date: '2026-12-03'
bin: '3'
---
### F-1203-index-unused-behind-an-or-filter — Index unused behind an OR filter
- **Date:** 2026-12-03 (EP-02)
- **Bin:** 3
- **Claim:** a per-row fill query had no index for its lookups, and once indexes were added its `own range OR session_id IN (subquery)` filter still forced a sequential scan of `turns` per episode. A union-all of the two sources used the indexes (rebuild 1:51 → 0:13 at real-data scale).
- **Action:** soft — indexes added to `0004` before it froze; fill rewritten as a union-all, same `search` on 5,200 benchmark episodes.
- **Notes:** not checkable without a query plan. The useful habit: claim a speed-up only with an EXPLAIN or a timing, and add a derived fill's lookup indexes in the same migration, before it freezes.
