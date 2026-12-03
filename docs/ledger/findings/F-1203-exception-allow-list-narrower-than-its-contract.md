---
id: F-1203-exception-allow-list-narrower-than-its-contract
kind: finding
title: 'Exception allow-list narrower than its contract'
date: '2026-12-03'
bin: '3'
---
### F-1203-exception-allow-list-narrower-than-its-contract — Exception allow-list narrower than its contract
- **Date:** 2026-12-03 (SL-01)
- **Bin:** 3
- **Claim:** the task said "any other exception → `<ExceptionType>`", but the code caught a fixed tuple (ruff BLE001 forbids a blind `except`), so a non-object JSON reply raised `AttributeError` as a raw traceback.
- **Action:** soft — `AttributeError` added to the tuple with a test; no control.
- **Notes:** not machine-checkable: a check cannot know which exceptions a third-party call can raise. The linter rule pushes code toward a list that can fall short of the contract.
