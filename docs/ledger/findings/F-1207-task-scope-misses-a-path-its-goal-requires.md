---
id: F-1207-task-scope-misses-a-path-its-goal-requires
kind: finding
title: 'Task scope misses a path its goal requires'
date: '2026-12-07'
bin: '3'
---
### F-1207-task-scope-misses-a-path-its-goal-requires — Task scope misses a path its goal requires
- **Date:** 2026-12-07 (LQ-04, #121)
- **Bin:** 3
- **Claim:** the task's Goal promised a gate on every promotion ("no lesson goes live until the judge has checked"), but its Scope left two paths open: `ready()` never listed a one-repo global, so the `everywhere` route could not fire in the dream, and "every existing caller keeps the default" left hand-run `bdongle reflect` promoting past the judge.
- **Action:** soft — the critic caught the first before the build, the code reviewer the second; both patched into the task.
- **Notes:** a planner check could list every caller of the gated function and ask the Scope to name each one; not machine-checkable as stated.
