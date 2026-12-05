---
id: F-1203-result-reports-a-default-not-the-action-taken
kind: finding
title: 'Result reports a default, not the action taken'
date: '2026-12-03'
bin: '3'
---
### F-1203-result-reports-a-default-not-the-action-taken — Result reports a default, not the action taken
- **Date:** 2026-12-03 (DR-04)
- **Bin:** 3
- **Claim:** `lessons.apply` returned `Applied('new', …)` from its narrow and replace branches, so a result meant to describe the action taken always said `new` there. DR-06 counts that field, so its narrowed and replaced counts would have stayed 0. Not machine-checkable: a literal can be the right answer.
- **Action:** soft — fixed in DR-04 round 3 with tests that pin the action per branch. Caught by DR-06's task-critic, not by DR-04's own tests or reviewers.
