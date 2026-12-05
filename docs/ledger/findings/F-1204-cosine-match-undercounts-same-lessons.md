---
id: F-1204-cosine-match-undercounts-same-lessons
kind: finding
title: 'Cosine match undercounts same lessons'
date: '2026-12-04'
bin: '3'
---
### F-1204-cosine-match-undercounts-same-lessons — Cosine match undercounts same lessons
- **Date:** 2026-12-04 (r3 `label score`)
- **Bin:** 3
- **Claim:** `label score` matches a reflector lesson to the gold lesson by embedding similarity at 0.75. Most pairs at 0.60–0.74 say the same thing in other words (34, 315, 677, 1352, 3101, 7888), and some at 0.6–0.7 are wrong (1647, 3174), so no threshold separates them. "matched 16/30" understates quality.
- **Action:** open — one sighting. A model judge (same lesson or not) is the likely fix; wait for more examples.
