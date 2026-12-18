---
id: F-1218-session-ownership-can-differ-from-call-ownership
kind: finding
title: 'Session ownership can differ from call ownership'
date: '2026-12-18'
bin: '2'
---
### F-1218-session-ownership-can-differ-from-call-ownership — Session ownership can differ from call ownership
- **Date:** 2026-12-18 (SR-02)
- **Bin:** 2
- **Claim:** A session upsert can change its host while older calls still point to files from another host.
- **Action:** Check the host and source of each linked file before using a call or its history. This check spans ingest and practice queries.
