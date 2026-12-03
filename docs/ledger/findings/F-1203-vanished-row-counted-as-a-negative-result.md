---
id: F-1203-vanished-row-counted-as-a-negative-result
kind: finding
title: 'Vanished row counted as a negative result'
date: '2026-12-03'
bin: '3'
---
### F-1203-vanished-row-counted-as-a-negative-result — Vanished row counted as a negative result
- **Date:** 2026-12-03 (DR-03)
- **Bin:** 3
- **Claim:** a per-item loop treated a row that disappeared mid-run (the episode `reflect.load` no longer finds) as the model saying "no", counting it as fn/tn and in the total, while the run's first query skips rows already gone. Not machine-checkable as stated: "None means missing" vs "None means no" is a reading of intent.
- **Action:** soft — fixed in DR-03 (skip it, recount the total after the loop), with a mutation-proven test.
