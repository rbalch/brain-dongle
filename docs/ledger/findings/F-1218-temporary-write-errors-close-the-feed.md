---
id: F-1218-temporary-write-errors-close-the-feed
kind: finding
title: 'Temporary write errors close the feed'
date: '2026-12-18'
bin: '3'
---
### F-1218-temporary-write-errors-close-the-feed — Temporary write errors close the feed
- **Date:** 2026-12-18 (SR-07)
- **Bin:** 3
- **Claim:** A database error during tag or undo could close Watch.
- **Action:** Surface failed writes in the feed and keep the selected case. Test recovery for both operations.
