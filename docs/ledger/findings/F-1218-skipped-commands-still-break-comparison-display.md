---
id: F-1218-skipped-commands-still-break-comparison-display
kind: finding
title: 'Skipped commands still break comparison display'
date: '2026-12-18'
bin: '3'
---
### F-1218-skipped-commands-still-break-comparison-display — Skipped commands still break comparison display
- **Date:** 2026-12-18 (SR-06)
- **Bin:** 3
- **Claim:** The scorer skipped unusable input but the display assumed an object.
- **Action:** Use the same request reader for inference and both displays. Test malformed inputs.
