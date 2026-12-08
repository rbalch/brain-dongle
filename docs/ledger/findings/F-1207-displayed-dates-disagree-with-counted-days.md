---
id: F-1207-displayed-dates-disagree-with-counted-days
kind: finding
title: 'Displayed dates disagree with counted days'
date: '2026-12-07'
bin: '3'
---
### F-1207-displayed-dates-disagree-with-counted-days — Displayed dates disagree with counted days
- **Date:** 2026-12-07 (LQ-01, #117)
- **Bin:** 3
- **Claim:** `lessons show` counted local days in its `sightings:` line but printed evidence dates in UTC, so three evidence lines on one printed date sat under `2 days`.
- **Action:** soft — fixed in the task (evidence dates print local); event lines stay UTC.
- **Notes:** checkable only as "one screen uses one time zone", which no linter sees; kept as taste until it recurs.
