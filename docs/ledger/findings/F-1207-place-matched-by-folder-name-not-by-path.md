---
id: F-1207-place-matched-by-folder-name-not-by-path
kind: finding
title: 'Place matched by folder name, not by path'
date: '2026-12-07'
bin: '3'
---
### F-1207-place-matched-by-folder-name-not-by-path — Place matched by folder name, not by path
- **Date:** 2026-12-07 (SV-03)
- **Bin:** 3 (a real bug class, but no machine check can tell a folder-name match from a path match in general)
- **Claim:** a rule that decides which repo or client something belongs to matches a bare folder name (anywhere in a path, or a cwd folder like `code`) instead of a whole-folder path prefix or the remote, so a same-named repo in another client, or a parent folder like `~/code`, crosses the client boundary.
- **Action:** soft — noted. SV-03 now uses the repo root by whole-folder prefix, cuts worktrees, and refuses `/`, `~` and roots fewer than two folders below `~`.
- **Notes:** the plan's place model (`prime.place` org candidates from cwd folders) was the shared cause; the spec's open question on folder-name org matching still stands for `lessons`. Accepted limitation: a folder one level below `/` (`/workspace`, `/mnt`) counts as a repo root; risk L2 × I3 = 6.
