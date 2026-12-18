---
id: F-1218-repeated-flags-hide-the-changed-token
kind: finding
title: 'Repeated flags hide the changed token'
date: '2026-12-18'
bin: '3'
---
### F-1218-repeated-flags-hide-the-changed-token — Repeated flags hide the changed token
- **Date:** 2026-12-18 (SR-04)
- **Bin:** 3
- **Claim:** Highlighting the first matching text marked the wrong flag when it repeated and missed flags split across lines.
- **Action:** Use the changed token span on each visible line. Regression tests cover repeats, wrapping and scroll. This depends on the display layout.
