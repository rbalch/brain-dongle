---
id: P-1203-display-tests-use-real-shaped-ids
title: "Display tests use real-shaped ids."
date: '2026-12-03'
---
- **P-1203-display-tests-use-real-shaped-ids: Display tests use real-shaped ids.** A test of what a
  command prints seeds made-up ids in each tool's real shape (a fresh uuid4 for a Claude session,
  `<uuid>/agent-<hex>` for a subagent, and Codex's and pi's own forms), not short stand-ins like `sess-abc`.
  A stand-in can pass on a display bug that only real shapes show, such as a cut prefix that is the same for
  every child. So the planner, for a task whose output prints or shortens an id, names such a fixture in the
  bullet or the Context, and the task critic flags a display bullet whose only fixture ids are stand-ins the
  bug would print the same way. From EP-01 review, where Ryan approved changing an assertion that had
  encoded that bug, 2026-12-03.
