---
id: P-1203-validation-tests-match-the-new-message
title: "Validation tests match the new message."
date: '2026-12-03'
---
- **P-1203-validation-tests-match-the-new-message: Validation tests match the new message.** When a check rejects bad
  input, match text unique to the new error. An older error can name the same key and let
  the test pass before the change. Verify the failure on the starting code. SL-01 review, 2026-12-03.
