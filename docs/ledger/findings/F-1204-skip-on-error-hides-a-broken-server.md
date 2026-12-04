---
id: F-1204-skip-on-error-hides-a-broken-server
kind: finding
title: 'Skip on error hides a broken server'
date: '2026-12-04'
bin: '3'
---
### F-1204-skip-on-error-hides-a-broken-server — Skip on error hides a broken server
- **Date:** 2026-12-04 (DR-11)
- **Bin:** 3
- **Claim:** once a bad reply skips one episode instead of failing the run, a server or setting that breaks every reply (a cap too low, a 200 with junk) ends every run `ok` and quietly marks the whole backlog skipped after two nights.
- **Action:** soft — fixed in DR-11's fix round: five bad replies in a row fail the run loudly; each is still recorded.
