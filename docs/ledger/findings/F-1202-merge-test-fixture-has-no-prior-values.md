---
id: F-1202-merge-test-fixture-has-no-prior-values
kind: finding
title: 'Merge test fixture has no prior values'
date: '2026-12-02'
bin: '3'
---
### F-1202-merge-test-fixture-has-no-prior-values — Merge test fixture has no prior values
- **Date:** 2026-12-02 (T-09)
- **Bin:** 3
- **Claim:** a check that an option merges (restic paths) used a fixture with nothing to merge into, so an `mkForce` overwrite passed.
- **Action:** soft — fixed in T-09.
