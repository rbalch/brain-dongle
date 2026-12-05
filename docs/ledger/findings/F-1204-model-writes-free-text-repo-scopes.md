---
id: F-1204-model-writes-free-text-repo-scopes
kind: finding
title: 'Model writes free-text repo scopes'
date: '2026-12-04'
bin: '2'
---
### F-1204-model-writes-free-text-repo-scopes — Model writes free-text repo scopes
- **Date:** 2026-12-04 (M3 landing live check, first r3 dream catch-up)
- **Bin:** 2
- **Claim:** the reflector wrote one repo as `repo:~/code/nixos`, `repo:nixos` and `repo:/workspace/...`, and one scope value was a sentence. Lessons for one repo never shared a scope, and full paths carried home and client folder names.
- **Action:** fixed in DR-16 (#87) for new reflections: the repo name comes from the episode's project. Scopes set by a merge `narrow` or a hand edit stay free text, and stored reflections keep their old values.
