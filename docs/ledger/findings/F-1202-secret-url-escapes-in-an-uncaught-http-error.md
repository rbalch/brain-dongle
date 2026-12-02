---
id: F-1202-secret-url-escapes-in-an-uncaught-http-error
kind: finding
title: 'Secret URL escapes in an uncaught HTTP error'
date: '2026-12-02'
bin: '2'
---
### F-1202-secret-url-escapes-in-an-uncaught-http-error — Secret URL escapes in an uncaught HTTP error
- **Date:** 2026-12-02 (T-03 to T-07, T-10)
- **Bin:** 2
- **Claim:** a POST to a secret URL caught `URLError, OSError, ValueError` but not `http.client.HTTPException`, so `InvalidURL` printed the URL in a traceback and wrote no rows. Checkable: every `urlopen` caller catches `HTTPException`, or catches broadly and logs the type only.
- **Action:** soft — fixed in T-10.
