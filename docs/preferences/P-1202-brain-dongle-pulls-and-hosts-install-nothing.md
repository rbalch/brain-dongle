---
id: P-1202-brain-dongle-pulls-and-hosts-install-nothing
title: "Brain-dongle pulls and hosts install nothing."
date: '2026-12-02'
---
- **P-1202-brain-dongle-pulls-and-hosts-install-nothing: Brain-dongle pulls and hosts install nothing.**
  Collection jobs, their config and their alerts run on brain-dongle and reach into hosts. A host gets
  nothing beyond the ssh access Ryan already has: no package, timer, config or credential into brain-dongle,
  above all on corporate machines. Hosts that cannot be reached get a reverse ssh tunnel that
  brain-dongle controls. From the M1 pull answer, 2026-12-02.
