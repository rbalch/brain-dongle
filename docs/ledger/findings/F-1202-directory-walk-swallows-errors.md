---
id: F-1202-directory-walk-swallows-errors
kind: finding
title: 'Directory walk swallows errors'
date: '2026-12-02'
bin: '2'
---
### F-1202-directory-walk-swallows-errors — Directory walk swallows errors
- **Date:** 2026-12-02 (T-02)
- **Bin:** 2
- **Claim:** `os.walk` without `onerror=` skips unreadable directories silently, so the run reports ok while files are missing. Checkable: grep for `os.walk(` without `onerror`.
- **Action:** soft — fixed in T-02.
