---
id: F-1202-untrusted-text-with-nul-reaches-postgres
kind: finding
title: 'Untrusted text with NUL reaches Postgres'
date: '2026-12-02'
bin: '2'
---
### F-1202-untrusted-text-with-nul-reaches-postgres — Untrusted text with NUL reaches Postgres
- **Date:** 2026-12-02 (T-02)
- **Bin:** 2
- **Claim:** collected text (records, error messages, heartbeat JSON) reaches a text or jsonb column with a NUL byte, and Postgres rejects the write.
- **Action:** soft — T-02 scrubs NUL in store.upsert and in error text.
