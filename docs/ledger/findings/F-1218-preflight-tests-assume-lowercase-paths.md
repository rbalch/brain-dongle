---
id: F-1218-preflight-tests-assume-lowercase-paths
kind: finding
title: 'Preflight tests assume lowercase paths'
date: '2026-12-18'
bin: '3'
---
### F-1218-preflight-tests-assume-lowercase-paths — Preflight tests assume lowercase paths
- **Date:** 2026-12-18 (SR-08)
- **Bin:** 3
- **Claim:** Three preflight checks lowercase the output but compare it to a case-sensitive temporary path. A mixed-case test root breaks the checks.
- **Action:** Keep existing tests unchanged in this plan. Run with a lowercase test root. A future test fix can compare paths in the original output. This depends on the assertion.
