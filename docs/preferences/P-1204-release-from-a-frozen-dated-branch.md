---
id: P-1204-release-from-a-frozen-dated-branch
title: "Release from a frozen dated branch."
date: '2026-12-04'
---
- **P-1204-release-from-a-frozen-dated-branch: Release from a frozen dated branch.** Never open a release PR to `main` from live `develop`: it keeps moving and dismisses approvals.
  Cut `release-YYYY-MM-DD` from develop's tip and PR that to `main`; fixes go on the release branch and merge back
  to `develop`. Ryan, 2026-12-04, M3 gold labeling.
