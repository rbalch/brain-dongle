---
id: F-1216-command-filter-missed-valid-argument-forms
kind: finding
title: 'Command filter missed valid argument forms'
date: '2026-12-16'
bin: '3'
---
### F-1216-command-filter-missed-valid-argument-forms — Command filter missed valid argument forms
- **Date:** 2026-12-16 (CR-02)
- **Bin:** 3
- **Claim:** A filter for local observations skipped some ordinary commands and missed some forms of authentication arguments. No general lint check can decide which arguments matter to Ryan.
- **Action:** Ryan chose to retain all valid local observations and handle an actual incident if one occurs. The examples came from synthetic tests.
