---
id: H-1203-reviewer-probe-reached-the-real-slack-api
kind: harness
title: 'Reviewer probe reached the real Slack API'
date: '2026-12-03'
bin: null
---
### H-1203-reviewer-probe-reached-the-real-slack-api — Reviewer probe reached the real Slack API
- **Date:** 2026-12-03 (SL-03)
- **Bin:** none (harness)
- **Claim:** the boundary reviewer's first scratch probe drove `App.dispatch` without `BDONGLE_SLACK_API_URL` set, so bolt's per-request `auth.test` went to slack.com with the synthetic token. It blocked the network for every later probe.
- **Action:** soft — noted. Nothing leaked (fake token); same shape as H-1202-reviewer-smoke-run-hit-the-live-database.
- **Notes:** reviewer briefs for code that calls an outside API should say to set the fake URL or block the network before any probe, not after.
