---
id: P-1202-collection-jobs-use-ryan-s-ssh-as-is
title: "Collection jobs use Ryan's ssh as is."
date: '2026-12-02'
---
- **P-1202-collection-jobs-use-ryan-s-ssh-as-is: Collection jobs use Ryan's ssh as is.** Jobs on brain-dongle
  that reach into other boxes run as ryan and use his `~/.ssh` (keys, config aliases, known hosts), not a
  dedicated or restricted key. Ryan keeps that ssh working everywhere anyway, and a second key path is
  per-host setup for no gain on his own machines. From the M1 pull answer, 2026-12-02.
