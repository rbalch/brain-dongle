# Find agents by SSH target

Run `bdongle console setup acme-dev` on Brain Dongle. Pick the company,
review one box and see its agents right away. Setup needs no file, copied
key, folder, account, branch, commit, PR, session ID or watch. Keep
[existing watch files](../../docs/agent-console.md) working.

## First run

1. Resolve the SSH target with the owner's existing configuration. Show the
   alias, resolved host, port and login. Accept only a plain target name.
   Treat files, paths and .toml arguments as watch files. Never fall back
   to SSH if a file fails to load.
   Show what Brain Dongle will read and keep, how often and until when.
   Ask for the company and one approval covering this login and scope.
   Declining saves nothing and reads no workspace.
2. Use strict OpenSSH verification with the owner's trusted hosts. Check
   the actual host key and login and remember them with the company and
   endpoint. Refuse an unknown or changed key. Explain how to verify it
   outside the console and rerun setup. Never trust a key just because
   the server offered it. Recheck identity on every connection, including
   interactive use. Verify login before running Herdr or Git. Reject
   any change in the resolved endpoint. Disable connection sharing,
   forwarding and remote commands that could bypass these checks.
3. Run the first read as part of setup. Show the box, live counts and
   agent locations. Repeat setup safely. Explain a missing prerequisite
   on the remote login path. No separate poll, timer or laptop install
   should stand between setup and the first useful screen.
4. Open `bdongle console`. Keep Inbox, Agents and Boxes. Start on Agents
   when there are registered boxes and no pending requests. Refresh while
   open and on demand. Keep navigation responsive when a box sleeps.
   `bdongle console list` also shows the last contact and roster in text.

A synthetic first read might show

```text
acme-dev    1 waiting    1 working    1 idle
Claude Code   waiting    w1:t1   payments     fix/tax
Codex         working    w1:t2   payments     fix/tax
Codex         idle       w2:t1   notes        outside Git
```

## What counts as an agent

Use the box's existing Herdr sessions. Read the workspace, tab, pane and
agent lists together where possible (`herdr api snapshot`). Filter on the
box. Never scan a home directory, parse a transcript or read pane output
to guess who is running. Discovery must leave focus and layout alone.

Show every Claude Code and Codex agent Herdr reports in scope, including
two in the same folder and one outside Git. Put blocked agents first as
waiting, followed by working and idle. Show done and unknown explicitly.
Blocked can mean a permission prompt. It does not authorize an answer.
A missing session ID or folder limits what we can do with a row but must
not hide it.

Get the folder from the foreground process when available, then the pane.
Use Git there when available to find the checkout, branch and current
commit (HEAD). Show useful context in details. A new commit updates the
details. It does not remove the agent or renew any old approval. Keep
GitHub and Slack out of basic setup. A watch can still pin a specific
checkout, account, PR and request under its own approval.

## Open choices for review

Herdr already reports the layout and status we need. Following it lets
Ryan keep working in his usual tabs. Creating a standard layout could
help on an empty box but needs separate rules for existing tabs. A new
session manager would have to track and reconnect clients itself. Only
revisit that option if Herdr cannot expose the sessions Ryan uses.

For direct control, try opening the selected agent in Herdr. First check
with synthetic sessions that the installed version can attach through SSH
without taking over another client. Require a fresh, unique match. If
the agent left or another agent took its pane, stop and refresh. If the
client cannot verify the target, offer a verified login and show the
location for manual selection. Never type into a pane.

Sending prompts from the console or starting and stopping agents would
each need separate controls. Reading a box grants none of those rights.
Settle the controls and any layout changes before submitting the spec.

## Refresh and trust

- One approval covers current and future agents within the stated scope.
  The default is one SSH login dedicated to one company. Explain that
  scope before reading. Do not enroll a mixed login under a single company.
  Reject conflicting registrations across boxes and watches, including
  different aliases for the same key and login. Revoke both together.
  Never infer permission from collection, an existing watch or a Git remote.
- Run the existing fixed Python helper over SSH. No Brain Dongle daemon,
  `gh` login or `bdongle-agent` needed. Accept only named operations and
  structured input. Allow only approved IDs, location, status and Git
  facts on the wire and in local storage. List these fields at approval.
  Exclude pane contents, free-text labels, titles, path-based session
  references, arbitrary tokens, task text, secrets and command output.
  Limit response sizes, strip controls and validate again on receipt.
  Do not feed the roster to Slack, models, search or training.
- Distinguish a successful empty list from missing Herdr, no access to
  its socket, incompatible output and a sleeping box. Show the last
  good contact and mark missed reads unknown. Exclude stale rows from
  live totals and disable actions. Restore status on the next good read.
  A failed read cannot prove an agent exited. Do not create a new Herdr
  session to discover whether one exists.
- Scope identity to company, verified endpoint and login, Herdr session,
  agent kind and client session ID. A pane ID locates an occupant for
  this read only. Keep distinct agents apart. Never transfer selection
  or an approval to a replacement. Show ambiguous matches for manual
  review. Reconcile starts, moves and exits on each successful read.
- Save the registration and latest permitted snapshot in local PostgreSQL
  with a new migration. Keep one row per box, separate from watches.
  Pause, resume, remove and company revocation must work without a watch.
  Resume requires a fresh read. Expiry and removal stop reads and purge
  saved details. Discard late results after pause, replacement or removal.
  Keep previous watch grants, expiry and delivery checks intact.

Inspect the proposed store with `bdongle console list` or locally with

```sql
select id, state, status, last_success, expires from console_box;
select id, jsonb_array_length(roster) as agents from console_box;
```

## Check the design

Run `seshat feature verify console-roster --json` in the development shell.
The [examples](acceptance.py) run the CLI with disposable PostgreSQL.
They replace SSHBox at three calls. `resolve(alias)` returns the endpoint,
`verify_host(target)` adds the verified host key and `roster(target, ...)`
reads the approved box. The remote `roster` operation uses fake Herdr and
Git. A successful read returns status `ok` and an `agents` list. An
unavailable snapshot returns `unknown`. No live tests.

Before building the live screen, extend the offline console demo. Try
`make demo-console` at 80×24 and 48×22. Keep `make demo` working.
Show two agents sharing a checkout, one without Git and a second box
that goes offline. Verify visible counts, row selection and recovery.

Test the whole setup with fake SSH and disposable PostgreSQL. Include
decline, repeated setup, changed alias, wrong login, key mismatch,
private data in labels, expired access during a read, a reused pane,
a named session, no Git or GitHub CLI and a pre-existing watch. Check
that the first roster appears without a second command and persists
across restart. Have a separate reviewer check SSH trust and data flow.

Before private use, verify that a noninteractive SSH login can reach the
same Herdr socket and see the same sessions as the user. If it cannot,
explain the missing access. Do not offer to clear the box.
