---
id: F-1203-guard-read-before-a-slow-call-is-not-rechecked
kind: finding
title: 'Guard read before a slow call is not rechecked'
date: '2026-12-03'
bin: '3'
---
### F-1203-guard-read-before-a-slow-call-is-not-rechecked — Guard read before a slow call is not rechecked
- **Date:** 2026-12-03 (DR-04)
- **Bin:** 3
- **Claim:** `lessons.apply` read the "already applied" row and the target's guard (killed, replaced, hand-edited) before a ~6 s model call, then wrote without reading again. A lesson killed during the call could still be narrowed, and two applies of one episode could both write. Round 2 found the in-transaction recheck itself was a plain read under READ COMMITTED.
- **Action:** soft — fixed in DR-04 (`for update` on the target, a per-episode advisory lock before the recheck), proven with two-connection tests. The cross-episode case (two episodes, same new rule) goes to DR-06 as a single-writer rule.
