---
id: F-1219-override-probe-discards-socket-settings
kind: finding
title: 'Override probe discards socket settings'
date: '2026-12-19'
bin: '3'
---
### F-1219-override-probe-discards-socket-settings — Override probe discards socket settings
- **Date:** 2026-12-19 (SR-09)
- **Bin:** 3
- **Claim:** The nested test replaced the socket even when the caller supplied a hostless URL.
- **Action:** Keep the caller settings for valid override tests. Check both forms of connection.
