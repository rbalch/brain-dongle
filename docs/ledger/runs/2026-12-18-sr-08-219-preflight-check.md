---
date: '2026-12-18'
title: 'SR-08 (#219) preflight check'
updates: []
sights: [F-1218-preflight-tests-assume-lowercase-paths]
---
### SR-08 (#219) preflight check
- F-1218-preflight-tests-assume-lowercase-paths (Bin 3). Three assertions in test_fl_preflight.py compare the original path with lowercase output. Count this as one finding.
- **Notes:** The test database reported a full disk. Use a separate PostgreSQL 18 test cluster with pgvector and a private socket for the remaining checks.
- **Preferences:** none
