---
id: H-1203-builder-ran-an-interactive-git-command
kind: harness
title: 'Builder ran an interactive git command'
date: '2026-12-03'
bin: null
---
### H-1203-builder-ran-an-interactive-git-command — Builder ran an interactive git command
- **Date:** 2026-12-03 (DR-04)
- **Bin:** none (harness)
- **Claim:** to revert a mutation the builder ran `git checkout -p`, which waits for input; it hung, was moved to the background, and left the mutation half-reverted until the builder noticed and restored it by hand before committing.
- **Action:** soft — builder briefs now forbid interactive commands (`-p`, editors).
