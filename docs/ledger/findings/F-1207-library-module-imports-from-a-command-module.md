---
id: F-1207-library-module-imports-from-a-command-module
kind: finding
title: 'Library module imports from a command module'
date: '2026-12-07'
bin: '2'
---
### F-1207-library-module-imports-from-a-command-module — Library module imports from a command module
- **Date:** 2026-12-07 (SV-01)
- **Bin:** 2
- **Claim:** a module under `src/brain_dongle/` outside `commands/` imports from `brain_dongle.commands.*` (checkable by AST: an import of `brain_dongle.commands` in a non-command module).
- **Action:** soft — noted, no control yet. A neutral text helper module (e.g. `clean`, `summarize`) would remove both sites.
- **Notes:** `reflect.py` imports `commands.show.summarize` (M3, noted then but not logged) and `prime.py` imports `commands.show.clean` (SV-01). No seam in AGENTS.md forbids it today; not a cycle.
