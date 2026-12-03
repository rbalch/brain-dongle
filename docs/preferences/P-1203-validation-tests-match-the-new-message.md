---
id: P-1203-validation-tests-match-the-new-message
title: "Validation tests match the new message."
date: '2026-12-03'
---
- **P-1203-validation-tests-match-the-new-message: Validation tests match the new message.** When a task
  adds a check that rejects bad input, its acceptance bullet names text only that new check produces,
  not just the key or field name: an older error (config's unknown-key error is the usual one) often
  names the same key and passes the test before the check exists. The planner writes the bullet with
  the new message, and the task critic flags a bullet whose only observable is text an
  existing error also prints. From SL-01 review, the fourth sighting of F-1202-test-cannot-fail-against-the-bug-it-names,
  2026-12-03.
