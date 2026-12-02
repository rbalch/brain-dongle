---
id: F-1202-stated-safety-property-has-no-acceptance-test
kind: finding
title: 'Stated safety property has no acceptance test'
date: '2026-12-02'
bin: '3'
---
### F-1202-stated-safety-property-has-no-acceptance-test — Stated safety property has no acceptance test
- **Date:** 2026-12-02 (T-01)
- **Bin:** 3
- **Claim:** the task scope said "each migration in its own transaction" but no acceptance bullet tested it; removing the transaction kept every test green.
- **Action:** soft — a planning habit, not machine-checkable.
- **Notes:** Postgres runs a multi-statement simple query as one implicit transaction, so the obvious "file body fails" test passes without the runner's transaction. The test that proves it makes the bookkeeping insert fail after the body succeeds.
