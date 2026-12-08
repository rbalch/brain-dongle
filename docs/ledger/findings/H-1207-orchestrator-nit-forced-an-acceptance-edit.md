---
id: H-1207-orchestrator-nit-forced-an-acceptance-edit
kind: harness
title: 'Orchestrator nit forced an acceptance edit'
date: '2026-12-07'
bin: null
---
### H-1207-orchestrator-nit-forced-an-acceptance-edit — Orchestrator nit forced an acceptance edit
- **Date:** 2026-12-07 (LQ-03, #118)
- **Claim:** the orchestrator forwarded a cosmetic nit (a stderr progress line for `judge score`) whose fix changed an acceptance assertion written before red; the reviewer blocked it, and the nit was backed out.
- **Action:** soft — backed out in the task.
- **Notes:** before forwarding a nit, check whether it touches output an acceptance test pins; if so, decline it or make it a follow-up.
