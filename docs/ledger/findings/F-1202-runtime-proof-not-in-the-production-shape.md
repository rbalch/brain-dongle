---
id: F-1202-runtime-proof-not-in-the-production-shape
kind: finding
title: 'Runtime proof not in the production shape'
date: '2026-12-02'
bin: '3'
---
### F-1202-runtime-proof-not-in-the-production-shape — Runtime proof not in the production shape
- **Date:** 2026-12-02 (webhook fix, #20)
- **Bin:** 3
- **Claim:** a systemd proof tested OnSuccess= and OnFailure= one at a time; set together on one target, systemd passes no MONITOR_* variables, so the shipped shape would have lost the ingest result.
- **Action:** soft — fixed in #20 with a templated alert unit, proven in the exact production shape.
