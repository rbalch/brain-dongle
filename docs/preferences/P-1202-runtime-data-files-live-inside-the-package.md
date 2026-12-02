---
id: P-1202-runtime-data-files-live-inside-the-package
title: "Runtime data files live inside the package."
date: '2026-12-02'
---
- **P-1202-runtime-data-files-live-inside-the-package: Runtime data files live inside the package.**
  Files the code reads at run time (SQL migrations, templates) go under `src/brain_dongle/` and load
  with `importlib.resources`, never at the repo root behind a wheel `force-include`. One path works
  the same in dev, tests and the Nix build. From the T-01 task-critic answer, 2026-12-02.
