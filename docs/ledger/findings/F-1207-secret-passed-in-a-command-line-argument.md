---
id: F-1207-secret-passed-in-a-command-line-argument
kind: finding
title: 'Secret passed in a command-line argument'
date: '2026-12-07'
bin: '2'
---
### F-1207-secret-passed-in-a-command-line-argument — Secret passed in a command-line argument
- **Date:** 2026-12-07 (SV-02)
- **Bin:** 2
- **Claim:** a shell script passes a secret as an argument (`curl -H "Authorization: Bearer $token"`), so any local user sees it in `ps` while the command runs. Checkable: a variable holding a token expanded inside a command's argv in `hooks/*.sh`.
- **Action:** soft — noted, no control yet. The fix is a file descriptor (`-H @<(printf …)`) and a test that the stub's argv holds no token.
- **Notes:** the spec's own hook snippet prescribed the argv form, so the plan carried it; the boundary reviewer caught it by watching `ps`.
