---
id: F-1202-failed-side-channel-does-not-change-exit-code
kind: finding
title: 'Failed side channel does not change exit code'
date: '2026-12-02'
bin: '2'
---
### F-1202-failed-side-channel-does-not-change-exit-code — Failed side channel does not change exit code
- **Date:** 2026-12-02 (T-08)
- **Bin:** 2
- **Claim:** a step whose failure is the only signal another component reads (the `_ship.json` heartbeat) logs its failure but leaves the process exit code 0.
- **Action:** soft — fixed in T-08; watch T-09 timers and T-10 alerts for the same shape.
