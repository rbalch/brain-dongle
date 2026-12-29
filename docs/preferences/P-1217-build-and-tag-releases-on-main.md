---
id: P-1217-build-and-tag-releases-on-main
title: "Build and tag releases on main."
date: '2026-12-17'
---
- **P-1217-build-and-tag-releases-on-main: Build and tag releases on main.** Starting
  after #168, use the main commit's UTC date for CalVer tags and let CI publish
  GitHub releases. In CI, run Nix builds on both Linux architectures only for PRs
  into main and pushes to main. This keeps routine PRs fast at the cost of later
  Nix feedback. Ryan chose the Usenaut flow during release planning on 2026-12-17.
  On 2026-12-29 Ryan chose to run `make check` only on pull requests.
  Skip it on pushes to `develop` and `main` to save CI time.
