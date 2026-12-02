---
id: F-1202-file-layout-not-surveyed-before-planning
kind: finding
title: 'File layout not surveyed before planning'
date: '2026-12-02'
bin: '3'
---
### F-1202-file-layout-not-surveyed-before-planning — File layout not surveyed before planning
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 3
- **Claim:** the plan surveyed record keys but not path shapes, so the real `subagents/workflows/<wf>/agent-*.jsonl` files were filed under their parent session and silently overwrote it.
- **Action:** soft — fixed in T-03 (`accepts` narrowed; unknown paths raise).
