---
id: F-1203-short-id-shows-the-parent-not-the-child
kind: finding
title: 'Short id shows the parent, not the child'
date: '2026-12-03'
bin: '3'
---
### F-1203-short-id-shows-the-parent-not-the-child — Short id shows the parent, not the child
- **Date:** 2026-12-03 (EP-01)
- **Bin:** 3
- **Claim:** a display cut a compound id (`<parent>/agent-<id>`) to its first 8 characters, so every subagent line of an episode printed the same parent prefix. The test passed because its fixture id was not shaped like a real one.
- **Action:** soft — fixed to print the part after the last `/`; P-1203-display-tests-use-real-shaped-ids distilled.
- **Notes:** not machine-checkable in general: whether a prefix tells items apart depends on the id scheme.
