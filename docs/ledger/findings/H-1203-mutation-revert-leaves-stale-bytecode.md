---
id: H-1203-mutation-revert-leaves-stale-bytecode
kind: harness
title: 'Mutation revert leaves stale bytecode'
date: '2026-12-03'
bin: null
---
### H-1203-mutation-revert-leaves-stale-bytecode — Mutation revert leaves stale bytecode
- **Date:** 2026-12-03 (DR-02)
- **Bin:** none (harness)
- **Claim:** a reviewer swapped two lines as a mutation and reverted within the same second; the file kept its size and mtime second, so Python reused the mutated `.pyc` and the next gate failed on correct code. Clearing `__pycache__` fixed it.
- **Action:** soft — reviewers clear `__pycache__` (or run with `PYTHONDONTWRITEBYTECODE=1`) after mutation checks.
