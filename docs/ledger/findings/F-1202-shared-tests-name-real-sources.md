---
id: F-1202-shared-tests-name-real-sources
kind: finding
title: 'Shared tests name real sources'
date: '2026-12-02'
bin: '2'
---
### F-1202-shared-tests-name-real-sources — Shared tests name real sources
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 2
- **Claim:** T-02 landing and status tests wrote files under real source names (`claude`, `codex`, `atuin/history.db`), so every parser task had to edit them. Checkable: tests outside a parser use a reserved no-parser source name.
- **Action:** soft — moved to `noparser` in T-03 and T-04, and to `records.db` in T-06. Parallel tasks off one base, one root cause: one sighting.
