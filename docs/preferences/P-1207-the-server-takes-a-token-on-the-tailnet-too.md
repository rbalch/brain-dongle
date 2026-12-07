---
id: P-1207-the-server-takes-a-token-on-the-tailnet-too
title: "The server takes a token on the tailnet too."
date: '2026-12-07'
---
- **P-1207-the-server-takes-a-token-on-the-tailnet-too: The server takes a token on the tailnet too.** The braindongle server checks a bearer token
  on every request, even though it only listens on the tailnet and localhost: a reverse tunnel from a corporate box
  reaches localhost. The token lives in the root-only secrets file. Ryan, M4 plan, 2026-12-07.
