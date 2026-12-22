---
id: P-1202-each-safety-branch-gets-its-own-test
title: "Each safety branch gets its own test."
date: '2026-12-02'
---
- **P-1202-each-safety-branch-gets-its-own-test: Each safety branch gets its own test.** Write a separate example
  for each way a safety check can fail. During review, verify that a fixture reaches each
  branch. For example, test a copy that opens but fails `pragma integrity_check` as well as
  one that fails to open. Ryan's answer on PL-02, 2026-12-02.
