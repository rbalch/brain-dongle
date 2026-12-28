# Agent console

Run `make demo-console` for the offline walkthrough. The
[owner guide](../../docs/agent-console.md) covers setup, private checks
and the contract for a company client.

## Choices made

- Start with an empty console. Migration 0040 keeps watch settings,
  evidence and actions separate from collection, search and training.
  An owner timer runs `bdongle console poll`. Expiry blocks access
  immediately. A poll or refresh removes expired content.
- Pin the SSH host key and account. Treat two missed intervals as stale.
  A verified login provides direct control. Keep permissions in the
  native client. Only a client that verifies the active request and
  enforces the approved operation can accept an instruction or answer.
- Require full display and storage permission before moving text.
  Keep other work local. Require explicit audience and archive grants
  for personal Slack review. Leave threads beyond one page and evidence
  over 2,000 characters per field for manual review.
- Commit an unknown outcome before dispatch. Resolve it by request ID
  without sending again. Keep receipt and later work separate.

## Checks

All 14 Seshat checks improved from failing to passing. None regressed
or remained blocked.
`nix develop -c make check` passed with 2,222 tests and two skipped nested probes.

A synthetic test follows a phone edit through the real service and
the SSH request format to one approved delivery. Another drives the
three tabs in a pseudo-terminal and checks that exit restores its settings.
The first full run caught missing migration key expectations. An existing
approval setup test failed once, then passed alone and in the full suite.

Independent reviewers checked the code, tests and data paths. Seshat
warns about repeat alerts and changes to the approved operation.
Regression tests cover duplicate polls, our own Slack replies, changed
action kinds and incomplete questions. Separate tests cover leaked SDK
logs and unrelated child process credentials.

## Before live use

No live database, company account, agent, Slack workspace or model took
part. Check the permitted data paths and retention, verify the pinned
identities and client capabilities, then test an offline box and revoked
account privately without sending work.
