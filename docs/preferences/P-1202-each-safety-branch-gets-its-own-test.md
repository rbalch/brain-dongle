---
id: P-1202-each-safety-branch-gets-its-own-test
title: "Each safety branch gets its own test."
date: '2026-12-02'
---
- **P-1202-each-safety-branch-gets-its-own-test: Each safety branch gets its own test.** A path that
  guards against bad data or a failed copy needs a test that reaches it; review alone is not enough.
  So the planner never writes such an outcome as one "fails with A or B" bullet when the fixture
  reaches only one branch: it writes one bullet per branch, each naming a fixture or test hook that
  reaches it, and the task critic flags any branch no named fixture reaches. From Ryan's answer on
  PL-02's torn-copy bullet (a copy that opens but fails `pragma integrity_check`), 2026-12-02.
