---
id: F-1202-one-bad-input-stops-every-later-host
kind: finding
title: 'One bad input stops every later host'
date: '2026-12-02'
bin: '2'
---
### F-1202-one-bad-input-stops-every-later-host — One bad input stops every later host
- **Date:** 2026-12-02 (T-02)
- **Bin:** 2
- **Claim:** a loop over hosts lets one exception (a NaN heartbeat the DB rejects, an unreadable host dir) escape the per-host scope, so hosts sorted after it never land and the run fails every night.
- **Action:** soft — fixed in T-02: per-host errors are collected, the rest lands, the run ends failed.
