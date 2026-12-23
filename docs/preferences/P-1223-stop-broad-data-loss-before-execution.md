---
id: P-1223-stop-broad-data-loss-before-execution
title: Stop broad data loss before execution.
date: '2026-12-23'
---
- **P-1223-stop-broad-data-loss-before-execution: Stop broad data loss before execution.**
  Ryan wants a fresh decision before an agent can wipe a directory tree,
  format a device or drop a database. Stop even if the exact target is
  unclear. Block if the client cannot ask safely. Leave ordinary reads,
  narrow cleanup and unusual commands without signs of broad loss to
  the usual checks. Ryan chose this during guard planning on 2026-12-23.
