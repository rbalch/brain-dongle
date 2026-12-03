---
id: F-1203-narrow-could-widen-a-lesson-to-global
kind: finding
title: 'Narrow could widen a lesson to global'
date: '2026-12-03'
bin: '3'
---
### F-1203-narrow-could-widen-a-lesson-to-global — Narrow could widen a lesson to global
- **Date:** 2026-12-03 (DR-04)
- **Bin:** 3
- **Claim:** a `narrow` merge reply with `new_scope_type` `global` turned a repo lesson into one that applies everywhere; nothing checked that a narrow narrows.
- **Action:** soft — a narrow to `global` is now `bad response: invalid merge` (in line with P-1203-global-scope-is-explicit).
