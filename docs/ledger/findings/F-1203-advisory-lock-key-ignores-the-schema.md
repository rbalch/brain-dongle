---
id: F-1203-advisory-lock-key-ignores-the-schema
kind: finding
title: 'Advisory lock key ignores the schema'
date: '2026-12-03'
bin: '3'
---
### F-1203-advisory-lock-key-ignores-the-schema — Advisory lock key ignores the schema
- **Date:** 2026-12-03 (DR-06)
- **Bin:** 3
- **Claim:** `dream.run` took a session advisory lock on one fixed key for the whole database, unlike ingest's `hashtextextended(<name> || current_schema(), 0)`. Two test runs in different schemas (parallel builders and reviewers) blocked each other and one went red with `AlreadyRunning`. Production has one schema, so it was a false red gate only. Could become a check (every `pg_*advisory*lock` key includes `current_schema()`), but this is the first sighting.
- **Action:** soft — fixed in DR-06 round 1 with a per-schema key and a test that a lock held in another schema does not block the run.
