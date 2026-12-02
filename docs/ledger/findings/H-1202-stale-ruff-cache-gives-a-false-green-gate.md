---
id: H-1202-stale-ruff-cache-gives-a-false-green-gate
kind: harness
title: 'Stale ruff cache gives a false green gate'
date: '2026-12-02'
bin: null
---
### H-1202-stale-ruff-cache-gives-a-false-green-gate — Stale ruff cache gives a false green gate
- **Date:** 2026-12-02 (T-01)
- **Claim:** `make check` in a builder worktree exits 0 while `ruff check --no-cache .` reports I001 in the same tree.
- **Action:** soft — this run's builder and reviewer briefs add `rm -rf .ruff_cache` by hand; the agent files and the Makefile still run plain `make check`. CI runs cold and would have caught it.
- **Notes:** the builder and the code reviewer both reported green from the same cache; only the boundary reviewer's fresh checkout saw red. Separate checkouts paid for themselves.
