---
id: F-1203-eval-failure-check-passes-on-option-conflict
kind: finding
title: 'Eval-failure check passes on option conflict'
date: '2026-12-03'
bin: '2'
---
### F-1203-eval-failure-check-passes-on-option-conflict — Eval-failure check passes on option conflict
- **Date:** 2026-12-03 (SL-02)
- **Bin:** 2
- **Claim:** a `nix/checks.nix` case that expects eval to fail sets, via `extendModules`, an option the base synthetic module already sets, without `lib.mkForce`; the two definitions conflict, so eval fails whatever the option's type and the check passes vacuously.
- **Action:** soft — fixed in the task with `mkForce`; no control yet.
- **Notes:** checkable: every bad-value case in `checks.nix` that overrides an option set in the base module must use `mkForce`. `nixosBadPull` escaped it only because it adds a new host rather than overriding one.
