---
id: F-1202-schema-tests-check-presence-not-constraints
kind: finding
title: 'Schema tests check presence, not constraints'
date: '2026-12-02'
bin: '2'
---
### F-1202-schema-tests-check-presence-not-constraints — Schema tests check presence, not constraints
- **Date:** 2026-12-02 (T-01)
- **Bin:** 2
- **Claim:** a migration test asserts column names and nullability but not data types, unique keys or FK delete rules, so changing any of those leaves the suite green.
- **Action:** soft — noted, no control yet.
