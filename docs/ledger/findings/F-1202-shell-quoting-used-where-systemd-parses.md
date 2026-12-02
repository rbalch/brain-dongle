---
id: F-1202-shell-quoting-used-where-systemd-parses
kind: finding
title: 'Shell quoting used where systemd parses'
date: '2026-12-02'
bin: '3'
---
### F-1202-shell-quoting-used-where-systemd-parses — Shell quoting used where systemd parses
- **Date:** 2026-12-02 (T-09)
- **Bin:** 3
- **Claim:** `escapeShellArgs` output went into `ExecStart`, which systemd parses itself and where `%` and `$` still expand.
- **Action:** soft — fixed in T-09 by escaping `%` and `$`.
