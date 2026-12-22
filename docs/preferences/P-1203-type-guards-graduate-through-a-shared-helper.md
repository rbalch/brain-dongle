---
id: P-1203-type-guards-graduate-through-a-shared-helper
title: "Type guards graduate through a shared helper."
date: '2026-12-03'
---
- **P-1203-type-guards-graduate-through-a-shared-helper: Type guards graduate through a shared helper.** Use one helper to read and
  check the types of fields from transcripts, Slack and model replies. Reject unexpected types.
  Move those callers to the helper before adding a check that requires it. Ryan chose this
  approach for these callers on 2026-12-03.
