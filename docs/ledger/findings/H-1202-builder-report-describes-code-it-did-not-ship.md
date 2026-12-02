---
id: H-1202-builder-report-describes-code-it-did-not-ship
kind: harness
title: 'Builder report describes code it did not ship'
date: '2026-12-02'
bin: null
---
### H-1202-builder-report-describes-code-it-did-not-ship — Builder report describes code it did not ship
- **Date:** 2026-12-02 (pi fix, #23)
- **Claim:** the builder reported that a no-result sibling call stays `unknown`. An edit meant to make that true never applied, and no test covered it, so the report described behaviour the code did not have.
- **Action:** soft — the reviewer caught it by running the code; a test now pins the shipped behaviour. Briefs already ask for output, not claims.
