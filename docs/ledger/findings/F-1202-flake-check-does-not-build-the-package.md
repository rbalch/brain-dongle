---
id: F-1202-flake-check-does-not-build-the-package
kind: finding
title: 'Flake check does not build the package'
date: '2026-12-02'
bin: '2'
---
### F-1202-flake-check-does-not-build-the-package — Flake check does not build the package
- **Date:** 2026-12-02 (T-09)
- **Bin:** 2
- **Claim:** `nix flake check` passes while `packages.<sys>.bdongle` fails to build, because no check depends on the package. Checkable: `checks.<sys>` includes the package.
- **Action:** soft — fixed in T-09 with `checks.package`.
