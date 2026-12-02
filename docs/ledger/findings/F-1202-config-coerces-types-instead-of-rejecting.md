---
id: F-1202-config-coerces-types-instead-of-rejecting
kind: finding
title: 'Config coerces types instead of rejecting'
date: '2026-12-02'
bin: '3'
---
### F-1202-config-coerces-types-instead-of-rejecting — Config coerces types instead of rejecting
- **Date:** 2026-12-02 (T-01)
- **Bin:** 3
- **Claim:** the config loader passed values through `int()`/`str()`, so `max_silent_nights = true` loaded as 1 and `inbox = 5` as `'5'`.
- **Action:** soft — fixed in the task; no control.
- **Notes:** kept in bin 3: a check cannot tell a coercing `int()` from a legitimate one, so the claim is not machine-checkable as stated.
