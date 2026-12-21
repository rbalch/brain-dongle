---
id: F-1218-turn-filter-hides-competing-call-ids
kind: finding
title: 'Turn filter hides competing call IDs'
date: '2026-12-18'
bin: '3'
---
### F-1218-turn-filter-hides-competing-call-ids — Turn filter hides competing call IDs
- **Date:** 2026-12-18 (SR-02)
- **Bin:** 3
- **Claim:** Filtering by turn before checking the native call ID can hide another turn with the same call.
- **Action:** Check the full session for competing calls before linking the report. The match depends on the event format.
