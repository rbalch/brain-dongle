---
id: F-1218-terminal-input-races-the-first-screen
kind: finding
title: 'Terminal input races the first screen'
date: '2026-12-18'
bin: '3'
---
### F-1218-terminal-input-races-the-first-screen — Terminal input races the first screen
- **Date:** 2026-12-18 (SR-08)
- **Bin:** 3
- **Claim:** A concurrency test sent a view key before the initial request appeared under load.
- **Action:** Wait for the actual synthetic case before switching views.
