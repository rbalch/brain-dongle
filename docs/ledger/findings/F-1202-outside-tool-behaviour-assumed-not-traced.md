---
id: F-1202-outside-tool-behaviour-assumed-not-traced
kind: finding
title: 'Outside tool behaviour assumed, not traced'
date: '2026-12-02'
bin: '3'
---
### F-1202-outside-tool-behaviour-assumed-not-traced — Outside tool behaviour assumed, not traced
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 3
- **Claim:** specs and builders mapped tool output to corrections without tracing the source: pi aborts during tool runs, Codex aborted-by-user output, a Codex budget stop taken as an interrupt, and atuin no longer setting `deleted_at`.
- **Action:** soft — fixed in T-04 and T-05; the atuin deletes question is raised on the landing PR.
