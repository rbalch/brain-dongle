---
id: H-1202-task-try-it-drops-the-public-schema
kind: harness
title: 'Task Try it drops the public schema'
date: '2026-12-02'
bin: null
---
### H-1202-task-try-it-drops-the-public-schema — Task Try it drops the public schema
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Claim:** task Try it blocks start with `drop schema public cascade` on the test DB, which the reviewer rules forbid, so every agent rewrites the step.
- **Action:** soft — briefs give a per-run schema; planner template to follow.
