---
id: H-1203-try-it-kill-needs-shell-job-control
kind: harness
title: 'Try it kill needs shell job control'
date: '2026-12-03'
bin: null
---
### H-1203-try-it-kill-needs-shell-job-control — Try it kill needs shell job control
- **Date:** 2026-12-03 (SL-01)
- **Bin:** none (harness)
- **Claim:** Try it blocks end with `kill %1; wait`, which needs job control; in the builder's non-interactive shell `kill %1` did nothing and `wait` hung until timeout. `kill $!` works in every shell.
- **Action:** soft — the SL-02 builder brief swaps it for `kill $!`; the task file itself is unchanged.
- **Notes:** the reviewer ran it under plain bash and it worked; the failure depends on the agent's shell.
