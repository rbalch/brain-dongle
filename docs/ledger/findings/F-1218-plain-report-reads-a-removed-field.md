---
id: F-1218-plain-report-reads-a-removed-field
kind: finding
title: 'Plain report reads a removed field'
date: '2026-12-18'
bin: '3'
---
### F-1218-plain-report-reads-a-removed-field — Plain report reads a removed field
- **Date:** 2026-12-18 (SR-01)
- **Bin:** 3
- **Claim:** A plain report still looked up a parse error timestamp after the query stopped returning it.
- **Action:** Show the stored error count and check the plain view against JSON. The available fields depend on this report.
