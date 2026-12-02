---
date: '2026-12-02'
title: 'Webhook fix (#20) triage'
updates: []
sights: [F-1202-outside-tool-behaviour-assumed-not-traced, F-1202-runtime-proof-not-in-the-production-shape, H-1202-release-merge-deleted-develop]
---
### Webhook fix (#20) triage
- F-1202-outside-tool-behaviour-assumed-not-traced: the task assumed `ExecStopPost` gets `CREDENTIALS_DIRECTORY`. The builder's runtime proof showed it does not.
- F-1202-runtime-proof-not-in-the-production-shape: code review round 1.
- H-1202-release-merge-deleted-develop: found by the orchestrator.
- Accepted, not logged: the credentials dir may be readable by ryan's processes while the alert unit runs. Recorded on #20 for Ryan's sign-off.
- **Preferences:** none
