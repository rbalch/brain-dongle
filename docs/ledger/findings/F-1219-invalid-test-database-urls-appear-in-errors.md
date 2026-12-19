---
id: F-1219-invalid-test-database-urls-appear-in-errors
kind: finding
title: 'Invalid test database URLs appear in errors'
date: '2026-12-19'
bin: '2'
---
### F-1219-invalid-test-database-urls-appear-in-errors — Invalid test database URLs appear in errors
- **Date:** 2026-12-19 (SR-09)
- **Bin:** 2
- **Claim:** A malformed or unsafe test URL could expose a password in a pytest failure.
- **Action:** Validate during configuration and suppress the raw parser error. Test with synthetic markers.
