---
id: F-1204-screen-misses-plainly-stated-facts
kind: finding
title: 'Screen misses plainly stated facts'
date: '2026-12-04'
bin: '3'
---
### F-1204-screen-misses-plainly-stated-facts — Screen misses plainly stated facts
- **Date:** 2026-12-04 (r3 tuning and `label score`)
- **Bin:** 3
- **Claim:** under r2 and r3, the screen returns `none` for some episodes where Ryan states a fact or workflow outright (keybindings 928, private keys 2291, release branch 3239, post-release steps 8034). They are the bulk of the remaining false negatives. A tighter pushback sentence (r3 first try) made it worse (recall 0.70).
- **Action:** open — one tuning pass; wait for more examples before another prompt change.
