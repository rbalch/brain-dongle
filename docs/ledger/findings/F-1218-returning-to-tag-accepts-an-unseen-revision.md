---
id: F-1218-returning-to-tag-accepts-an-unseen-revision
kind: finding
title: 'Returning to Tag accepts an unseen revision'
date: '2026-12-18'
bin: '3'
---
### F-1218-returning-to-tag-accepts-an-unseen-revision — Returning to Tag accepts an unseen revision
- **Date:** 2026-12-18 (SR-08)
- **Bin:** 3
- **Claim:** Refreshing every stored revision on return could let an old choice overwrite another writer.
- **Action:** Sync only the edits made in this session and reject a stale save.
