---
adr-id: ADR-0003
status: accepted
date: 2026-12-03
components: [alert, slack, nix]
tags: [slack, alerts, secrets]
decision-makers: [Ryan Balch]
related-adrs: []
supersedes: []
superseded-by: []
---

# ADR-0003: Use a Slack bot app over Socket Mode, not an incoming webhook

## Summary (Y-Statement)

In the context of braindongle telling Ryan when collection breaks and, later, Ryan talking to the service,
facing an incoming webhook that can only post,
we decided for Ryan's own Slack bot app, posting with a bot token and listening over Socket Mode,
and against keeping the webhook or using the HTTP Events API,
to achieve one Slack path that can both post and answer, with no public URL on brain-dongle,
accepting an always-on daemon that holds both tokens as ryan, and the `slack-sdk` and `slack-bolt` dependencies.

## Context and Problem Statement

M1 chose an incoming webhook (`docs/specs/m1-collector.md`, *Decisions*) because alerts only posted.
Ryan now wants to talk to braindongle through Slack and already has an app for it. A webhook cannot
receive anything, so two-way Slack needs a bot either way; keeping the webhook beside it would mean two paths.

## Decision Drivers

* Two-way Slack, starting now with `status`.
* No inbound port, public URL or tunnel on brain-dongle.
* One delivery path and one secrets file.

## Considered Options

1. **Bot app, Socket Mode**: bot token for posting, app-level token for an outbound websocket.
2. **Bot app, HTTP Events API**: Slack calls a public HTTPS endpoint signed with the signing secret.
3. **Keep the webhook** for alerts and add a bot only for conversation.
4. **Webhook only** (as built).

## Decision Outcome

Chosen option: **"Bot app, Socket Mode"**, because it meets every driver. The HTTP Events API needs a
public endpoint into a home box. Keeping the webhook beside the bot keeps two credentials and two code
paths for one channel. A webhook alone cannot answer.

### Consequences

* Good, because alerts and replies share one client, one channel and one secrets file.
* Good, because nothing listens on brain-dongle; the daemon dials out.
* Bad, because a daemon runs all the time and holds both tokens as ryan; any ryan process can read them.
* Bad, because two new dependencies (`slack-sdk`, `slack-bolt`, both in nixpkgs).

## Implementation Guidance

* **Affected paths:** `src/brain_dongle/slack.py`, `src/brain_dongle/secrets.py`, `src/brain_dongle/slackbot.py`, `src/brain_dongle/alert.py`, `nix/nixos-ingest.nix`
* **Pattern:** tokens in root-only `/etc/bdongle/secrets.toml`, passed to units with `LoadCredential`; mention text matched against fixed words only.
* **Anti-pattern:** a token in Nix, the store, a repo, a log line or an exception message; a second Slack path.

## More Information

Spec: `docs/specs/m1-slack.md`. Supersedes the webhook decision in `docs/specs/m1-collector.md`.
