---
id: P-1207-agents-reach-braindongle-through-one-server
title: "Agents reach braindongle through one server."
date: '2026-12-07'
---
- **P-1207-agents-reach-braindongle-through-one-server: Agents reach braindongle through one server.** Session-start hooks and MCP clients on every host talk to one HTTP daemon on brain-dongle;
  nothing is installed on client boxes. A hook is a curl, pi gets a small extension. A client CLI that could act on
  a box can come later as a wrapper over the same API. Ryan, M4 plan, 2026-12-07.
