---
id: H-1203-try-it-fake-server-outlives-the-builder
kind: harness
title: 'Try it fake server outlives the builder'
date: '2026-12-03'
bin: null
---
### H-1203-try-it-fake-server-outlives-the-builder — Try it fake server outlives the builder
- **Date:** 2026-12-03 (DR-02)
- **Bin:** none (harness)
- **Claim:** after its Try it the builder left `tests/fakellm.py` running (once under `timeout 120`, once under `timeout 90`), so its return arrived as "waiting on its own background work". The orchestrator's own `pkill -f tests/fakellm.py` then matched its own shell and killed it.
- **Action:** soft — briefs say to stop the fake; use `pgrep`/`kill <pid>`, never `pkill -f` with a pattern that appears in the calling command.
