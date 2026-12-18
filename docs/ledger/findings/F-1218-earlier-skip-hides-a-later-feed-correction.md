---
id: F-1218-earlier-skip-hides-a-later-feed-correction
kind: finding
title: 'Earlier skip hides a later feed correction'
date: '2026-12-18'
bin: '3'
---
### F-1218-earlier-skip-hides-a-later-feed-correction — Earlier skip hides a later feed correction
- **Date:** 2026-12-18 (SR-08)
- **Bin:** 3
- **Claim:** A saved Feed correction still counted as skipped in Tag.
- **Action:** Count the later answer once, including on resume. Restore the skip on undo.
