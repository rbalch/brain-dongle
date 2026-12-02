---
id: F-1202-config-target-can-reach-ssh-as-an-option
kind: finding
title: 'Config target can reach ssh as an option'
date: '2026-12-02'
bin: '3'
---
### F-1202-config-target-can-reach-ssh-as-an-option — Config target can reach ssh as an option
- **Date:** 2026-12-02 (PL-01)
- **Bin:** 3
- **Claim:** a config value used as an ssh host passed validation while starting with `-`, so rsync would hand it to ssh as an option (`ssh://-oFoo/`).
- **Action:** soft — fixed in PL-01 (the host may not start with `-`). Config is root-owned and trusted, so low risk; no machine check for "argv word from config".
