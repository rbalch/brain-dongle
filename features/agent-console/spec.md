# Run company agents from one terminal

Ryan opens `bdongle console` to see which requests need him, who is working
and which machines have gone quiet. He can revise a proposal from personal
Slack and approve the same revision once from either screen. Each company
keeps its own accounts, credentials, code and tools on its machines.

Try [the design and examples](../../docs/plans/2026-12-28-agent-console-design.md)
with `make demo-console`. The demo and [browser sketch](../../docs/plans/agent-console.html)
use synthetic data. The sketch shows a changed PR and a lost reply. The
terminal sets the layout and keys. Keep `make demo` and its shortcuts intact.

## First complete flow

1. Ryan registers Acme and North. Both have a payments PR #42. On Acme he
   approves a watch for the PR, an associated Slack thread and Claude's
   session. Show the exact sources, allowed fields, schedule, end time and
   alert destination. Support a one-time check, pause, resume and cancel.
   A due check can run when the terminal is closed. Start with no watches.
   Bind approval to those settings. Changes or expiry require new approval
   before further reads or alerts. Resume cannot extend an old grant.
2. A check fails and a teammate asks about it. Match the full PR identity,
   thread reference and verified checkout within Acme. Show one item with
   evidence, a proposed instruction and its destination. Keep North separate.
   Leave unmatched evidence visible. Offer candidates for uncertain links.
   Never join by number, text, time, branch or pane alone.
3. A repeat poll or restart preserves the item and sends no duplicate alert.
   Group repeated failures. Report a missed read as unknown with last success
   time. Do not infer that checks passed or an agent stopped. A later good
   read restores status. Catch up once after a missed interval.
4. Ryan can ask a follow-up, edit the draft, defer, deny or approve. Show
   the full text, revision, expiry and verified target before approval. A
   message in a thread can change a draft. Only an explicit approval of the
   current revision starts work. A changed draft invalidates old controls.
5. After approval send just that instruction to the verified session on
   Acme. Show whether the agent received it. Keep the later result separate.
   A proposed fix, a publish step or a Slack reply needs its own decision.
   For a shipping question, distinguish passing checks, merge and deployment.
   Report a missing deployment record as unknown.
6. For a company reply show the sender, workspace, channel, thread and exact
   text. Use the approved account on that box. If access only covers reading,
   leave a draft for manual use and disable sending.

## Terminal

- **1 Inbox** uses all available rows. Start with a subject, owner/repo,
  destination, state and short preview. Keep the range and totals visible.
  At 80×24 show six previews or 18 compact rows with **c**. A bigger
  terminal shows more. Clip only previews. Enter opens scrollable details
  and history. Esc restores the row and page. Approve only from a complete
  review. Tab picks an action, arrows move and Enter confirms the choice.
- **2 Agents** shows each live session once, waiting first, then working
  and idle. Pin counts. Include a short task, agent, box and repo. At narrow
  widths show the selected checkout below. Enter shows branch, PR, checks
  and current work. Offer a verified live terminal for direct control.
- **3 Boxes** shows reachability, last contact, counts and the selected
  machine's roster. Keep stale sessions out of live totals. Follow the same
  target across tabs and refreshes by stable ID. Say when it has no request
  or disappears. Never select a replacement for an open decision.

Use **1–3** or left/right for tabs, up/down for rows, `[` and `]` or
PgUp/PgDn for pages, Home/End for the ends, **?** for examples and **q**
to quit. Show a key guide in each mode. Support cursor motion and literal
brackets while editing. Name the destination alongside color and optional
icons. Honor NO_COLOR. Test 48×22, 80×24, resize and overlong input. Strip
terminal controls from remote text. Restore the terminal on exit or error.
Keep demo reset and simulated phone actions out of the live command.

## What can run

Use local PostgreSQL with a forward migration for company policy, verified
targets, watches, evidence references, work items, proposals, decisions and
attempts. No changes to company repos or permanent service on the laptops.
Keep [collection](../../src/brain_dongle/pull.py), history, existing Slack
status and help, learning and command approval behavior intact. Existing
SSH collection access never opts a machine into console operations.
Keep console registrations out of collector status. Give decisions a
separate owner. Access to bot status grants no decision access.

- Deny new connections and data flows until configured. Show a setup and
  capability check per box. Bind a company to verified host identity, user,
  provider account, repo remote and worktree. Pin the branch, head, session,
  current question or message destination as applicable. Detect account
  changes, reused panes and ambiguous matches. Block stale actions.
- Run named reads over SSH for Git state, GitHub PRs and checks, live
  agents and permitted company Slack threads. Send structured arguments.
  No shell fragments, secrets or arbitrary remote commands from content.
  Prefer Herdr when available. Plain SSH still supports repo checks.
  A transcript alone cannot prove a session is live.
- Limit writes to an approved instruction or answer to a verified agent
  and an approved reply to one company thread. Require the client to check
  the active request at delivery and enforce the approved limits. If it
  cannot, show the reason and hand off to Herdr, SSH or the native client.
  Keep agent permission prompts there. Never type into an unverified pane.
  Use approved company Slack API access on the box. Never extract desktop
  sessions or forward company credentials to Brain Dongle.
- Extend the [personal Socket Mode bot](../../src/brain_dongle/slackbot.py)
  with one thread per decision. Verify the authenticated event, workspace,
  channel, thread, message, user and revision for every interaction. Reject
  replay, expiry, wrong identity and mismatched actions. Disable link
  previews, unintended mentions and action markup from untrusted text.
  An alert-only policy allows a generic notice with no identifying details
  or controls. Off sends nothing. When details cannot travel, review locally.
  Require permission for the audience and retention of the whole Slack
  payload, including fallback text, IDs and metadata. Temporary terminal
  display grants no such permission. Send a generic alert only if allowed.
- Separate allowed reads, temporary display, retention, model use and
  personal Slack for each company. Begin with permitted status and opaque
  references. Require opt-in for summaries, live text and saved history.
  Filter on the company box before transfer. Check again at each use. Keep
  restricted text out of logs, errors, arguments, history, search, model
  inputs, other clients and training. If those limits cannot hold, keep
  the operation local to the company. Revocation stops watches and pending
  actions and invalidates buttons. Enforce retention on local copies.
  A revocation cannot recall messages someone already received.

## One decision across two screens

Create an immutable revision for each exact action, including its evidence,
destination and policy. When storage rules forbid saving the draft, keep
only an allowed reference and recheck the original at review and delivery.
If that is impossible, require manual handling. Denial closes a proposal.
Later suspends it until review or expiry. Never renew approval on resume.

Check identity, policy, freshness, target and allowed operation again.
Claim one current revision in a transaction shared by both clients. Record
an attempt before delivery and bind a unique request ID to it. Recheck the
target at the receiving end. Do not hold a transaction over network I/O.
A change before dispatch needs fresh review. After a possible send, a
timeout, crash or missing receipt means **Outcome unknown**. Preserve that
state across restarts. Check receipts without repeating the action. Never
offer a blind retry. Record the actor, revision, time and safe outcome.

Python and PostgreSQL handle routing, watches and decisions. Company agents
handle company reasoning. Keep the whole flow usable without the Spark.
Defer central model trials, autonomous writes, automatic permission grants,
new agent provisioning, direct GitHub writes and a web app. Treat Slack
text, PRs, tool output and model suggestions as evidence only.

## Verify before enabling any company

Run `seshat feature verify agent-console --json` in the development shell.
[Acceptance](acceptance.py) exercises the shared decision service with
synthetic observations, a fake box and disposable PostgreSQL. The Python
calls define the narrow boundary both clients use. Keep test inputs out
of production commands. The demo tests separately cover terminal behavior.

Also test simultaneous approvals on separate connections, interrupted
delivery, expiry, watch changes, missing clients, hostile text, policy
downgrades and every alert mode with fake services. Try a changed channel,
an expired watch, a status-only user and a newly registered console box.
Confirm the old status response reveals no new host. Inspect stored records,
logs and outbound requests for forbidden fields. Verify old bot commands
and the collector still work. Have a separate reviewer trace these paths.

Before live setup, Ryan checks each company's allowed data paths, identities,
Slack grants and whether its agent client can safely bind an answer. Verify
an offline box and a revoked account without sending real work. Leave
unverified actions disabled. No live test or company access in this PR.
