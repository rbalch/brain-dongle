---
id: P-1203-display-tests-use-real-shaped-ids
title: "Display tests use real-shaped ids."
date: '2026-12-03'
---
- **P-1203-display-tests-use-real-shaped-ids: Display tests use real-shaped ids.** Use synthetic IDs in the
  format each tool produces. For Claude, use a fresh UUID for a session and
  `<uuid>/agent-<hex>` for its children. When testing shortened IDs, include two children
  of the same session so the test catches a display that shows only their shared prefix.
  EP-01 review, 2026-12-03.
