---
id: F-1202-uri-built-from-a-raw-path
kind: finding
title: 'URI built from a raw path'
date: '2026-12-02'
bin: '2'
---
### F-1202-uri-built-from-a-raw-path — URI built from a raw path
- **Date:** 2026-12-02 (T-08)
- **Bin:** 2
- **Claim:** a `file:` URI is built with an f-string from a filesystem path, so `?`, `#` or `%` in the path change its meaning (SQLite dropped `mode=ro` and opened a writable DB elsewhere). Checkable: grep for `f'file:`.
- **Action:** soft — fixed with `Path.as_uri()`.
