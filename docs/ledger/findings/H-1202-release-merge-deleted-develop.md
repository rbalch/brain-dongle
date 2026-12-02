---
id: H-1202-release-merge-deleted-develop
kind: harness
title: 'Release merge deleted develop'
date: '2026-12-02'
bin: null
---
### H-1202-release-merge-deleted-develop — Release merge deleted develop
- **Date:** 2026-12-02 (webhook fix, #20)
- **Claim:** merging the develop → main release PR (#19) with "delete branch on merge" on removed `develop` from GitHub; found when the next PR into develop failed.
- **Action:** soft — develop restored at 0de0068; after each release merge, check develop still exists. Ryan to decide on the repo setting.
