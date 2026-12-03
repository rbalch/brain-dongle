---
id: P-1203-migrations-applied-to-the-real-db-are-frozen
title: "Migrations applied to the real DB are frozen."
date: '2026-12-03'
---
- **P-1203-migrations-applied-to-the-real-db-are-frozen: Migrations applied to the real DB are frozen.** Ryan
  applies a task's migration to `braindongle` from the branch to see real data early, when it only adds
  derived, rebuildable tables or columns. From then on that migration file never changes; a fix is a new
  migration. From the M2 real-data answer, 2026-12-03.
