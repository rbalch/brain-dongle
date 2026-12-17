---
adr-id: ADR-0005
status: proposed
date: 2026-12-17
components: [decisions, serve]
tags: [codex, tailscale]
decision-makers: [Ryan Balch]
related-adrs: [ADR-0004]
supersedes: []
superseded-by: []
---

# ADR-0005 · Let the owner choose the approval model connection

## Context

A model can pass a synthetic health check while approval scoring refuses
its URL. The URL scheme alone cannot distinguish HTTP over an encrypted
tailnet from HTTP on the LAN. The latter exposes private command text
and lets someone on the path change a prediction.

## Decision

Use the [transport table](../specs/first-live-run-feedback.md#one-transport-decision-for-approval-scoring).
Prefer a verified Tailscale connection. Keep HTTPS and the existing
attested local forward. Let the owner explicitly accept the risk of plain
HTTP for live decisions. Report which protection the request actually uses.

## Alternatives considered

- Requiring Tailscale Serve would add a TLS endpoint on the model host.
- Requiring a persistent SSH forward would add another service to maintain.
- Accepting all HTTP silently would hide the risk of altered approvals.

## Consequences

The service must verify peer identity and path on the connection it uses.
An unavailable verifier can interrupt scoring. The operator can select a
different transport explicitly. A warning cannot prevent disclosure or
forgery. The owner accepts those risks when choosing insecure live traffic.
