---
id: H-1202-reviewer-smoke-run-hit-the-live-database
kind: harness
title: 'Reviewer smoke run hit the live database'
date: '2026-12-02'
bin: null
---
### H-1202-reviewer-smoke-run-hit-the-live-database — Reviewer smoke run hit the live database
- **Date:** 2026-12-02 (T-09)
- **Claim:** a reviewer ran `bdongle db migrate` from the Nix build with the default URL, applying 0001_m1 to the live `braindongle` DB (empty tables, the same migration the nightly unit runs).
- **Action:** soft — briefs now require `BDONGLE_DATABASE_URL` set to the test DB for any smoke run; noted to Ryan.
