---
id: F-1219-preview-tests-can-reach-host-defaults
kind: finding
title: 'Preview tests can reach host defaults'
date: '2026-12-19'
bin: '2'
---
### F-1219-preview-tests-can-reach-host-defaults — Preview tests can reach host defaults
- **Date:** 2026-12-19 (SR-09)
- **Bin:** 2
- **Claim:** A preview without test settings could read the host configuration and try the application database.
- **Action:** Supply isolated CLI fixtures and a fake receiver. Pin local defaults to the disposable socket.
