---
id: F-1207-scope-fallback-moves-a-lesson-out-of-its-scope
kind: finding
title: 'Scope fallback moves a lesson out of its scope'
date: '2026-12-07'
bin: '3'
---
### F-1207-scope-fallback-moves-a-lesson-out-of-its-scope — Scope fallback moves a lesson out of its scope
- **Date:** 2026-12-07 (DR-17)
- **Bin:** 3 (a data-boundary bug class; no machine check can tell a narrowing from a move in general)
- **Claim:** a rule that replaces or repairs a lesson's scope from the current context (the episode's repo, a model value) does not check the new scope sits inside the old one, so one client's lesson can be moved into, and served in, another client's repo.
- **Action:** soft — noted. DR-17's narrow now keeps repo and org lessons in place and lets a language lesson narrow only to itself or a repo or org.
- **Notes:** my own task wording mandated the fallback; the boundary reviewer found it. Related: F-1207-place-matched-by-folder-name-not-by-path.
