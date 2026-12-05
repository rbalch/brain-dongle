---
id: F-1204-prompt-version-test-hard-codes-a-version
kind: finding
title: 'Prompt version test hard-codes a version'
date: '2026-12-04'
bin: '1'
---
### F-1204-prompt-version-test-hard-codes-a-version — Prompt version test hard-codes a version
- **Date:** 2026-12-04 (DR-14 code review)
- **Bin:** 1
- **Claim:** `tests/test_lessons.py::test_a_new_prompt_version_does_not_reapply` uses the literal `'r2'` as the "new" version. While r2 was current it compared r2 with r2 and proved nothing.
- **Action:** open — build the value from `reflect.PROMPT_VERSION` in a later task.
