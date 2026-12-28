# One inbox for agents across machines

Design note · 28 December 2026 · [Implementation scope](../../features/agent-console/spec.md)

Ryan wants to leave his desk with several agents running and still handle a
decision from his phone. Each company keeps its own accounts, tools and
work on its machines. Brain Dongle tracks the work, remembers the context
and brings Ryan the next decision.

Run `make demo-console` from this checkout in a terminal at least 48 columns
wide and 22 rows tall. Try 80 by 24 first. The demo uses fake data, keeps
edits in memory and makes no requests. `make demo` still opens practice.

- Use **← →** for tabs and **↑ ↓** for rows. Press **f** to focus.
  In any list, press `[` for the previous page or `]` for the next.
  **PgUp** and **PgDn** also work.
- **1 Inbox** has 21 sample requests. At 80 by 24, you can read six
  previews or press **c** to scan 18 single-line rows.
  **Home** and **End** jump to the first and last
  request. **Enter** opens the full request. Press **Tab** to pick an
  action with the arrows and **Enter** to choose it. **Esc** takes you
  back to the same row.
- **2 Agents** starts with 20 sample sessions. Each row shows a task.
  The five waiting sessions come first, followed by ten working and five
  idle sessions. The totals stay visible. Try `]`, `[`, **Home** and
  **End**. Press **Enter** for the full task, branch, PR and checks.
  **Esc** returns to the same row. Narrow windows keep the selected
  machine and owner/repo below the list.
- **3 Boxes** groups the same sessions by machine. Select Codex on Acme
  in Agents, then switch to Boxes. The pointer follows the session.
  **Enter** expands the roster. Offline boxes show only their last known
  sessions. Return to Inbox to approve or revise a proposal.
- Read **To** to see where approval would send the draft. Claude uses
  amber, Slack purple and Codex blue. Press **i** to toggle Nerd Font
  icons. The service names stay visible with icons or color off.
- On Acme, press **s** for a phone preview of personal Slack. This
  sends nothing. Press **e** to edit the draft. Move with the arrows,
  **Home** and **End**. Press **Enter** to save. Press **Esc** to return to
  the list. Press **Enter** to check the new revision, then **y** to
  simulate approval.
- Select North for a reply draft. Press **s** to see what an alert can
  show. Try Grove for an offline session or Vale for a Codex task. Press **?** for the key
  guide, **0** to reset outside the guide or **q** to quit.

The [browser sketch](agent-console.html) shows both views side by side.
It also simulates a changed PR and a lost acknowledgement. Use the terminal for the current layout. The rest of
this note describes the proposed product.

## One decision, two views

A watch reports a failed check on Acme's payments PR #42. Another company
also has a payments PR #42. Ryan sees two distinct items. Acme's item links
the failed check, a thread that mentions the PR by URL and the Claude
session working on that checkout.

1. Ryan opens the Acme item. The console proposes asking the existing agent
   to investigate the failure and report back. It shows the machine, repo,
   worktree, branch, account, session and exact instruction.
2. Away from his desk, Ryan opens the matching thread in personal Slack.
   Acme allows the details in this example. He asks the agent to also check
   the last migration. Brain Dongle shows the revised proposal in both
   views. The old button expires. Discussion alone starts no work.
3. Ryan presses **Approve** on his phone. Brain Dongle checks the target
   again and sends the instruction once. The terminal shows who approved
   which revision and whether the agent acknowledged it.
4. Claude reports a cause and suggests a fix. Ryan can inspect the evidence,
   change the plan, deny it or save it for later. Editing code, publishing
   the change and posting a company reply each need their own approval.
   For a reply, Ryan sees the sender, workspace, channel, thread and full text.

If the laptop falls asleep before step 3, both views show when it last
answered. On reconnect, verify the target and show a fresh proposal.
If the connection drops after dispatch, show **Outcome unknown**. Check
the existing session or service for a receipt before offering another
attempt. A second click or a restart must never send the same action twice.

## What Ryan wants to control

| View | What Ryan can do |
| --- | --- |
| Inbox | See decisions first. Open one item with its history, evidence, current state and proposed next step. |
| Agents | Find each live agent, its machine, repo, branch, PR and current work. Open Herdr for direct control where available. |
| Boxes | See session counts by machine and who is working, waiting or idle. Check when an offline machine last answered. |

Keep repo details with the agent. Surface failed checks and review requests
in Inbox, even when no agent is running. Use **Ask** from a work item to
give a goal and confirm the target.

Keep a visible key guide, help with examples and a clear distinction
between viewing an item and approving it. A console answer goes only to
a verified, still-open question in the same session. If the agent cannot
check that condition when it accepts the answer, open its terminal.
Handle permissions and complex exchanges in the native client.

Ryan can approve a watch once, including what it reads, on which boxes,
how often, until when and where it reports. Show what changed once,
group repeated failures and allow pause or cancellation. A missed check
means **unknown**. A watch may propose an investigation. Starting or
steering an agent still waits for Ryan.

## Where the work runs

Keep company settings in local PostgreSQL. A company can have several
machines, repos, account identities and approved Slack workspaces. A
machine name alone cannot identify an account. At setup, verify the
available identities and show what each connection can actually do.
Store references to accounts. Leave credentials on the relevant machine.
Send only the settings the operation needs. Add no files to client repos.

Use SSH for named operations on the selected box. Prefer an existing Herdr
session for live work and direct access. Plain SSH can still check a repo.
Mark historical sessions as such. A pane may have a new occupant. Recheck
the host, user, repo remote, worktree, branch, revision and agent session
as applicable. Stop on a mismatch. Never silently switch boxes or accounts.

Keep the [collector](../../src/brain_dongle/pull.py) read-only. The right
to collect history grants no right to act. Keep the console's action
permissions separate from the collector and from command approval training.
Use fixed operations with checked arguments. Treat messages, PRs, repo
files, tool output and model replies as evidence. None can grant access
or supply shell commands for the console to run.

### Two Slack connections

- **Personal Slack** extends the [existing bot](../../src/brain_dongle/slackbot.py),
  which currently responds to allowed users in one channel with status or
  help. Give each decision a thread. Check the workspace, channel, thread,
  Ryan's user ID and the current request on every button press. If only a
  generic alert may leave the company, omit names, URLs, titles and the
  approval button. If alerts are off, send nothing.
- **Company Slack** runs on the company box. Use a company-approved
  integration with the needed [Slack user permissions](https://docs.slack.dev/authentication/tokens/).
  Check read and reply access separately. A desktop login alone does not
  establish API access. Without a suitable connection, offer a manual
  handoff to Slack. Never copy desktop session credentials.

### What may travel

Start with status and references only where the company permits them.
Some references reveal names or titles. Use opaque IDs where needed.
Decide separately what Ryan can view here, what the database can keep,
what can go to the Spark and what can appear in personal Slack. A company
may allow a summary, a temporary full view or saved history. If the full
proposal must stay on the laptop, review it there.

Check indirect copies too. Agent transcripts, shell history, hooks, logs,
search, lessons and training exports can retain text after a view closes.
Before enabling a new data flow, verify every path or keep the content
out of that path. The existing [agent search](../../src/brain_dongle/mcptools.py)
can widen its scope. Give company agents a search limited to their allowed
records. Keep client facts and decisions within that company. Only Ryan's
general work habits can carry across clients.

## Proposed design

Use a persistent **work item** for the goal. Attach evidence and decisions
to it so a terminal restart, agent change or move to Slack preserves the
thread of the work. Link records using company and verified source IDs.
A shared branch name, similar wording or a model guess can suggest a link.
Ask Ryan when more than one session fits.

| Record | What it remembers, within the company's limits |
| --- | --- |
| Watch | Approved read scope, schedule, destination, last check and stop time |
| Work item | Goal, company, targets, evidence references, session and last known state |
| Proposal | Exact operation, target, content or local reference, revision and expiry |
| Attempt | One decision, who made it, when it ran, receipt or unknown outcome |

Both views read the same proposal. An edit replaces it. Denial closes it.
Later leaves it pending until expiry. Accept one decision for the current
revision in a database transaction. Check permissions and current target
again before dispatch. If the facts change, ask again. Keep an approval
distinct from an attempt, an acknowledgement and a verified result.

### Who guides the work

| Component | Responsibility |
| --- | --- |
| Python and PostgreSQL | Schedule checks, compare results, track state, enforce limits, request decisions and record outcomes. |
| Inkling on the Spark | Try interpreting a request, finding the relevant item and drafting a summary or proposal from allowed facts. |
| Decision model on the Spark | Test which items merit an interruption and which option Ryan might prefer. Compare predictions with actual decisions. |
| Company agent | Investigate, reason about the code and carry out the approved task with that company's tools. |

No model grants permission. Keep the menus, watches, status reports and
approval buttons usable with the Spark offline. If an instruction is
ambiguous, show candidates or ask for the missing detail. If a box cannot
enforce the proposed limits, offer a manual handoff.

A larger central model could help weigh priorities across projects. It would
need access to more context and consume more inference time. First compare
rules alone, rules with Inkling and, where permitted, a stronger model on
the same synthetic conversations. Measure wrong targets, missed references,
extra questions, corrections and response time. Include changed instructions,
two clients with similar names and a request to repeat an earlier action.
Any client disclosure or unauthorized action fails the trial. Use evidence
from the remaining mistakes to decide whether a larger model earns its cost.

## Trial checklist

Try the mockups with two companies, one stale session and one shared
decision. Revise it on the phone, check the terminal, then approve it once.
Repeat with a changed PR head and a lost acknowledgement. Check that the
screens explain what happened and give no way to send blindly.

Test long prompts, a narrow window and a denied request in the terminal.
Test missing Slack access and an offline Spark.
Before live use, verify which agent clients can bind
an answer to an open question, which company connections Ryan may use and
what each company permits outside its machines. Those checks can vary by
box. This design assumes no new service on the laptops.
