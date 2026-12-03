---
id: H-1203-agents-overwrote-each-other-s-scratch-script
kind: harness
title: "Agents overwrote each other's scratch script"
date: '2026-12-03'
bin: null
---
### H-1203-agents-overwrote-each-other-s-scratch-script — Agents overwrote each other's scratch script
- **Date:** 2026-12-03 (EP-04, EP-05)
- **Claim:** parallel builders and reviewers share one session scratchpad; two wrote a Try it script to the same `tryit.sh`, so one agent's run executed the other's edits (an EP-04 builder saw lines it had not written).
- **Action:** soft — later briefs told each agent to name its own script; no result was wrong, since the transcripts matched across reruns.
- **Notes:** briefs that run agents in parallel should give each a unique scratch subfolder.
