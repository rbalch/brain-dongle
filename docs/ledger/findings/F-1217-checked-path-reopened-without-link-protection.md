---
id: F-1217-checked-path-reopened-without-link-protection
kind: finding
title: 'Checked path reopened without link protection'
date: '2026-12-17'
bin: '2'
---
### F-1217-checked-path-reopened-without-link-protection
- **Date:** 2026-12-17 (FL-05)
- **Bin:** 2
- **Claim:** A path check followed by a separate read can follow a link swapped in after the check. Setup could then copy unrelated bytes into a backup.
- **Action:** Open with O_NOFOLLOW and check the open file before and after reading. The regression test swaps a link during setup.
