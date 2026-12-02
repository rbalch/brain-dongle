---
id: F-1202-runtime-data-outside-the-package
kind: finding
title: 'Runtime data outside the package'
date: '2026-12-02'
bin: '2'
---
### F-1202-runtime-data-outside-the-package — Runtime data outside the package
- **Date:** 2026-12-02 (T-01 task-critic)
- **Bin:** 2
- **Claim:** a file loaded with `importlib.resources` lives outside `src/brain_dongle/` and reaches the package only through a wheel `force-include`, so editable installs and tests cannot find it.
- **Action:** soft — caught at plan review; preference P-1202-runtime-data-files-live-inside-the-package.
