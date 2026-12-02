---
id: H-1202-squash-base-taken-from-the-root-checkout
kind: harness
title: 'Squash base taken from the root checkout'
date: '2026-12-02'
bin: null
---
### H-1202-squash-base-taken-from-the-root-checkout — Squash base taken from the root checkout
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Claim:** the orchestrator ran `git merge-base origin/epic HEAD` from the root checkout, whose HEAD is develop, and squashed T-07 onto develop, folding T-01 and T-02 into its commit. Caught before the PR opened.
- **Action:** soft — redone on the right base and force-pushed; squash now names the base SHA or runs `-C <worktree>`.
