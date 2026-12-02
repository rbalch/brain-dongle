---
id: F-1202-parser-json-accepts-what-jsonb-rejects
kind: finding
title: 'Parser JSON accepts what jsonb rejects'
date: '2026-12-02'
bin: '2'
---
### F-1202-parser-json-accepts-what-jsonb-rejects — Parser JSON accepts what jsonb rejects
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 2
- **Claim:** `json.loads` accepts `NaN` and `Infinity`, which Postgres jsonb rejects, so the whole file fails at store time; very deep nesting raises `RecursionError`. The failure is loud and per file.
- **Action:** none yet — candidate for one shared strict-JSON helper. Seen in T-04 and T-05 reviews of one batch: one sighting.
