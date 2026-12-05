---
id: H-1204-ci-watch-passed-before-checks-registered
kind: harness
title: 'CI watch passed before checks registered'
date: '2026-12-04'
bin: null
---
### H-1204-ci-watch-passed-before-checks-registered — CI watch passed before checks registered
- **Date:** 2026-12-04 (DR-14, #86)
- **Claim:** `gh pr checks --watch` right after opening a PR exited 0 with "no checks reported", and the orchestrator merged #86 before CI ran. CI, the epic's CI and the local gate were all green afterwards.
- **Action:** soft — wait for the run id to appear (`gh run list --branch <b>`), then `gh run watch --exit-status`, before merging. Used for #87 and #88.
