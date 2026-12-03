---
id: F-1202-path-flag-can-alias-a-scanned-directory
kind: finding
title: 'Path flag can alias a scanned directory'
date: '2026-12-02'
bin: '2'
---
### F-1202-path-flag-can-alias-a-scanned-directory — Path flag can alias a scanned directory
- **Date:** 2026-12-02 (PL-02)
- **Bin:** 2
- **Claim:** a CLI path flag for scratch output (`--staging`) accepted a directory inside one that another step walks (the inbox, walked by land), so raw files would be ingested. Checkable: every scratch/output path flag resolves and rejects the scanned roots and their children.
- **Action:** soft — fixed in PL-02 (exit 2 when the resolved DIR is the inbox or inside it).
