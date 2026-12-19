---
id: H-1219-test-file-churn-exhausts-a-directory-index
kind: harness
title: 'Test file churn exhausts a directory index'
date: '2026-12-19'
bin: null
---
### H-1219-test-file-churn-exhausts-a-directory-index — Test file churn exhausts a directory index
- **Date:** 2026-12-19 (SR-09)
- **Claim:** Repeated table resets and schema rebuilds used the same database directory across test runs. The ext4 directory index filled while the disk still had space.
- **Action:** Give each local pytest run a new PostgreSQL cluster. Share it only across workers of that run. Keep an explicit test URL for CI and other callers.
