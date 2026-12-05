---
id: F-1204-correction-count-includes-permission-denials
kind: finding
title: 'Correction count includes permission denials'
date: '2026-12-04'
bin: '3'
---
### F-1204-correction-count-includes-permission-denials — Correction count includes permission denials
- **Date:** 2026-12-04 (M3 landing live check, gold labeling)
- **Bin:** 3
- **Claim:** `episodes.corrections` (the `corrections` view) counts every denied tool call, including denials by the agent harness's own permission policy and missing tool grants. Of the 20 gold episodes drawn as `corrected`, 13 held no pushback from Ryan; 3 got a lesson. The reflector's pass 2 runs on these, and the count overstates how often Ryan corrects an agent.
- **Action:** open — a follow-up after M3 lands: count only user denials (`denied_by = 'user'`) and interrupts, or weigh policy denials apart. Not fixed in M3.
