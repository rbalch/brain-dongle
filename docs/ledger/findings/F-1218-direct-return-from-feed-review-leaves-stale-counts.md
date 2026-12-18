---
id: F-1218-direct-return-from-feed-review-leaves-stale-counts
kind: finding
title: 'Direct return from feed review leaves stale counts'
date: '2026-12-18'
bin: '3'
---
### F-1218-direct-return-from-feed-review-leaves-stale-counts — Direct return from feed review leaves stale counts
- **Date:** 2026-12-18 (SR-08)
- **Bin:** 3
- **Claim:** Returning directly to Tag after editing a single case missed the saved answer and revision.
- **Action:** Sync the edited case when leaving its review and test direct and indirect returns.
