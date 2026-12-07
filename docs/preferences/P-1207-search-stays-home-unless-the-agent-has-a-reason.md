---
id: P-1207-search-stays-home-unless-the-agent-has-a-reason
title: "Search stays home unless the agent has a reason."
date: '2026-12-07'
---
- **P-1207-search-stays-home-unless-the-agent-has-a-reason: Search stays home unless the agent has a reason.**
  Agent-facing search of past sessions defaults to the caller's own repo or org, since another codebase's
  sessions may not apply and may belong to a different client. An agent may widen it when it has a reasonable
  need; hits outside the caller's place are marked, and the tool tells the agent to be cautious about anything
  drawn from them. Don't block the wide search outright. This is search, not served lessons:
  P-1207-only-how-ryan-works-crosses-repos still governs what prime and `lessons` serve. The `bdongle search` CLI
  is Ryan's and stays unscoped. Ryan, SV-03 review, 2026-12-07.
