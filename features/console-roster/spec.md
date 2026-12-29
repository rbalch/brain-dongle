# See every project and answer agents from one place

Ryan opens `bdongle console`, enters an SSH name and company for each
box and sees what every Claude Code and Codex agent is doing. He can
give work to an agent, see progress and decide what happens next
without visiting each machine. When he steps away, personal Slack
brings him the same decisions. He replies once and work continues.

Keep each project's workflow. One box can have four codebases, each
with different tools, tabs and review rules. Start with the decisions
that need Ryan, then show what changed and who is working. Let him expand a
project to see the actual sessions. Never require Seshat, a standard
layout or a specific PR tool to appear here.

```text
Acme   acme-dev          4 projects                   2 need you
  Payments   PR #42      Proposed feedback    Review or edit
  Web        Planner     Waiting              Choose a rollout date
  Reports    Seshat      Working              3 of 5 tasks complete
  Docs       Preview     No agent             Terminal open
```

## Two ways to start

Add Acme and North. Each already has a payments tab. Give Acme's Codex
a goal from the console. Close the console. Answer its question in Slack.
Reopen the console and see that **the same Codex session on Acme**
received the answer and continued. North received nothing. No return
to Herdr, manual poll, separate watch or clipboard step was necessary.

Now try a box with no open projects. Ryan says “Let's update the catalog
on acme-dev.” Brain Dongle finds `~/code/catalog`, opens a workspace
and starts a plan. Ryan can see the same tabs in Herdr. Repeating the
request after a lost connection creates no duplicate tabs or agents.

## Where the work runs

- Run the work in the selected company's client on its box,
  using its own account, subscription, tools and credentials. This includes
  planning, coding, tests and delegated follow-ups. A company name alone
  cannot prove which account will pay. Verify the client and account on
  the box before assigning work. If the account changes or cannot be
  verified, pause delivery and explain how to reconnect. Never retry on
  a different box, charge a personal account or call a central model to
  finish company work. Keep credentials on the box.
- Brain Dongle coordinates jobs and keeps permitted context. It follows
  Herdr as tabs and sessions change. Ryan can still open Herdr for direct
  control. Routine work must succeed from Brain Dongle.
- Later, local models could answer routine questions under company rules
  and send the rest to Ryan. Keep that future decision separate from
  doing the work. This feature records permitted decisions with their
  source. It grants no model access, training or automatic approvals.

## Add boxes

On first launch show **Add box**. Keep it in Boxes so Ryan can add
more. Ask only for SSH name and company. Show one plain-language review
of the detected settings and company permissions before enabling them.
Reuse existing approvals within scope. Prompt only for missing access or
an actual change in scope. Never ask for a commit, repo, PR, account ID,
session, schedule or hand-written config. `bdongle console setup acme-dev`
uses the same flow. Keep [existing watch files](../../docs/agent-console.md)
working.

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
   agent locations. Discover every agent and show its current task and
   last meaningful update where permitted. Never require **Track job**
   to see activity, assign work or answer a question. Repeat setup safely.
   Explain missing tools on the remote login path. Show the first roster
   without a separate poll, timer or laptop install.
4. Go straight to the live console after adding a box. Keep Inbox,
   Agents and Boxes available. Start with a project summary in Agents
   when there are registered boxes and no pending requests. Add a Jobs
   view inside Agents. Show open jobs even with no live agent. Refresh while
   open and on demand. Keep navigation responsive when a box sleeps.
   `bdongle console list` also shows the last contact and roster in text.

## See the project as it runs

Show the projects on each box, including workspaces with no live agents.
Keep each workspace, tab and pane in Herdr order in the project view.
Cross-project Agents still puts waiting agents first. Link both views
by verified IDs. A synthetic example with permitted labels follows.

```text
Acme / acme-dev / payments             1 decision
  Planner    Claude Code    Waiting   Reuse the payments table?
  Seshat     Codex          Working   Checking retry limits
  Watch      Seshat         3/5 done  1 in review

North / north-dev / docs
  Editing    Claude Code    Working   Updating examples
  Preview    Terminal
```

- Show the same locations Ryan will find when he connects directly.
  A Watch tab can show progress without counting as another agent.
  Keep arbitrary layouts. Never infer a role, project, account or right
  to send from a label. Use workspace and tab IDs when labels cannot
  leave the box. Reflect renames, moves and new tabs on the next refresh.
- Where the repo uses Seshat and allows the read, run the trusted
  `seshat progress --json` on that box in the verified checkout.
  Show task counts, latest allowed update, open decisions and reviews.
  Read once per clone per refresh. Do not run repo scripts or parse Watch
  output. If unavailable, show the layout and mark progress unavailable.
  Keep other projects useful without Seshat.
- Group a Seshat decision and its agent question only when an explicit
  request link proves they match. Send one alert. Return the answer to
  that agent. Let the agent record the decision in Seshat. Never treat
  an observation as a right to change task state. For a review without
  a connected request, show what needs attention and where to review it.

## Start a project from a goal

**Start work** takes a goal in ordinary language from the console or
the verified owner's approved personal Slack conversation. In Slack,
require an explicit start action and box. In the console, also accept
the selected box. Keep starts separate from replies to open questions.
Discovery, polling, reboot and text from a repo, an agent or another
Slack user cannot initiate a launch.

1. On the named box, check Herdr first. Match the project against the
   actual checkout, including the worktree. Use labels as hints only.
   Reuse a unique match even if Ryan renamed the workspace. Never create
   a second workspace just because the planner is busy.
2. Otherwise look for the named project in that box's configured code
   folder (default `~/code/` on the remote login). Limit lookup to direct
   children. Verify the resolved directory and repo on the box. Reject
   traversal, symlink escapes and command fragments. A fuzzy match,
   conflicting worktrees or several candidates need a choice with paths.
   If none match, offer to change the folder or pick another project.
   Never clone, initialize or modify a repo during lookup.
3. Reuse a healthy Herdr session even if it has unrelated workspaces.
   Select the approved session before creating anything. After a reboot,
   start a stopped server only for an approved start when the box allows it.
   Verify support for unattended startup first. If access fails, report
   the problem. A missing socket alone does not prove Herdr is stopped.
   Never recreate every old workspace, replay an old job or restore
   approval from the previous session.
4. Check launch rights before any change. In a new workspace, use its
   first shell for **Work**, then add three tabs in order. Use the
   verified folder for all four. Preserve focus.

| Tab | On creation | Later |
| --- | --- | --- |
| Work | A shell for Ryan | Never use it for automation. |
| Planner | Start the configured client in read-only mode | Bring the plan and questions to Inbox and permitted Slack. |
| Seshat | Reserve the tab | Start an agent to coordinate implementation only when needed and approved. |
| Watch | Show `seshat watch` where available and authorized | Otherwise show why progress is unavailable. No extra agent. |

5. In an existing workspace, add only the roles this task needs. Keep
   custom layouts. A verified Orchestrator can serve the Seshat role.
   Never rename tabs or assume a tab's duties from its name. Respect
   the repo's own workflow if it does not use Seshat.
6. **Keep the current client.** If the right role already runs Claude
   Code and Ryan configured Codex, leave Claude running. Route a request
   only to the verified, available agent. If busy, blocked or uncertain,
   report its state without interrupting it or launching a substitute.
   Only for a vacant role, check Ryan's saved repo override, then his
   box default. Let Ryan set these in Boxes. Ignore repo-supplied settings.
   Never guess from installed programs or fall back to another client.
   Explain a missing setting, unavailable client or account mismatch.
7. Show the resolved destination and action. An explicit goal with one
   clear match and approved launch rights starts planning right away.
   Bind the request to the company, box, checkout and role. Verify the
   live client, account and read-only mode before delivering the goal.
   Leave an incompatible client alone and explain why. Pass the goal
   as data, never as shell input or client launch arguments. Require Ryan's
   go-ahead and the repo's normal approvals before implementation.

Recheck rights and the live layout before each change. Keep a request ID and the
created workspace, tab and session IDs. Serialize starts for one checkout.
After a timeout, reconcile the actual state and finish missing steps only.
Never send the goal again without proof it did not arrive. Stop on an
unexpected occupant. Report partial setup and leave existing work intact.
Learning layouts from past projects can come later.

## Turn on PR feedback where Ryan wants it

1. From a project, box or the full list, choose **PR feedback**. Preview
   coverage by company and repo. Offer the current selection or all
   current projects in one review. Show unsupported projects and why.
   Adding a box never starts reviews. New repos need their own opt-in.
2. Reuse a connected reviewer already watching that repo. Confirm its
   source and scope through the client. A tab called `pr-feedback` is a
   hint. If a watcher may already exist, resolve the overlap before
   starting another. Never replace a working reviewer or change how
   it posts. Turning off forwarding leaves independent watchers alone.
3. For an uncovered repo, offer to watch PR changes with the company's
   own tools on that box and ask an approved existing agent for a short
   review. Show the account, project rules and potential use of the
   company's subscription before activation. Default to draft feedback.
   If the provider or agent is unavailable, show the gap. Never switch
   providers. Let Ryan pause or remove coverage.
4. Claim one review per company, provider host, full repo, PR and head
   commit before dispatch. Keep event IDs as evidence. Check receipts
   after a lost response. Never retry blindly. Check the approved box,
   provider account, repo and reviewer on dispatch and receipt. Job
   handoffs and forwarding convey no review or posting rights.
   A second checkout, restart or duplicate notification must not start
   another review. Keep different repos' PR #42 separate. A new commit
   retires old proposals. Verify the PR again before an approved post.
   Keep work, diffs, credentials and billing on each company's box.
5. Send the short result, including what needs Ryan and what already
   happened, through the same Inbox and Slack flow as any other agent.
   Keep quiet when nothing changed. Read failures mean unknown.

## One inbox on two screens

Bring the same actionable questions, approval requests, failures that
need a decision and requested results to the console and permitted Slack
destination. Show progress in the console without a message for each
update. Group repeat notices. Keep both views in sync on edits, answers,
expiry and receipts. Existing action approvals still show the exact
action before Ryan approves. A quick answer applies to a question only.

From any available agent choose **Give work**, enter the goal and
review the exact destination and text before sending. Use the current
session. Use **Start work** to create a workspace and launch agents.
Confirm receipt and show later progress separately. Keep **Track job**
optional.

### Review feedback without reconnecting

The client identifies a proposal, revision or result separately from
the words in the company agent's summary. Show the same item in the
TUI and Slack, with the full permitted detail one action away.

```text
Acme · payments · Planner · Claude Code · acme-dev
Proposed feedback · Nothing posted yet
Ask for a test covering two retries after a timeout.
[Yes]  [No]  [Suggest changes]  [Details]
```

Ryan replies “Cover a duplicate charge too.” The same Claude session
receives his words, revises the feedback and sends back a new proposal.
Close the old controls. Yes accepts that proposal, No rejects it, and
free text asks for changes. For an action like posting a review, show
the exact text and destination for approval before posting. Accepting
a summary alone cannot publish anything.

```text
Acme · payments · Planner · Claude Code · acme-dev
Feedback posted · Asked for tests for timeouts and duplicate charges.
[Follow up]  [Details]
```

Use **Posted** only with evidence. A reply to completed feedback sends
a follow-up to the same live agent. It never repeats the post or rewrites
history. Show when the agent is gone. Keep these messages separate from
ordinary status changes and from shell permission prompts.

### A question, then a handoff

1. Ryan starts Claude Code in his usual Herdr tab. It appears in Agents.
   Ryan has not created a job. Claude asks whether to reuse the payments
   table. The console flags Inbox, including while Ryan views another tab.
   Where permitted, personal Slack posts the same question with choices
   in its own thread. Identify the company, box and asking agent.
2. Ryan replies “Use the existing table” in that thread. That answer goes
   straight to the waiting Claude request. A choice or typed answer in
   Inbox works the same way. Both screens show the result. A second reply
   cannot reach Claude. This flow works with the console closed. Show a
   subsequent progress update separately from the delivery receipt.
3. From Agents, Ryan picks **Track job** and enters “Check payment retries.”
   Keep one job with its goal, owner, short progress updates, questions,
   answers, decisions, handoffs and outcome from then on. Show the source
   and time of each entry. Do not import earlier conversations. Let Ryan
   also start with a goal in Jobs and choose an existing agent.
4. Ryan picks **Hand off**, selects Codex on a second Acme box, reads and
   edits a short draft with the goal, progress and next step, checks the
   destination and sends it. Use permitted fields and Ryan's edits.
   No model or full transcript required. Never offer a different company's
   agents. Recheck this on receipt even for a forged selection.
5. Show the transfer as pending until the chosen agent acknowledges it.
   Only then change the job's owner. Leave the source session alone.
   Claude's tab closes. After a console restart, Ryan can still see the
   job, both agents and the handoff. Record the eventual result separately.
   Idle, done, offline and an accepted instruction never complete a job
   by themselves. Let Ryan close the job with an outcome.
6. Tie each transfer to the current owner and job revision. Allow only
   one unresolved transfer. Block a competing send or close until it
   resolves. Recheck both grants. A rejection keeps the old owner.
   Only the current owner may post progress for that job.

## Send answers to the waiting client

Every connected agent can ask, even without a job. Tracking controls
history. It never grants write access. Keep only the transient request
and receipt needed to answer an untracked question. Purge text on
resolution or expiry. Show when a Slack copy can outlive the local one.

- Offer an optional per-user integration during setup. Show changes and
  permissions first. Preserve other settings, support retry and undo,
  and say when a client needs a restart. Leave repos alone. No service
  on the box. Ship working support for both Claude Code and Codex in
  this feature. Do not require Ryan to supply a missing executable.
- Prove the client path first. Try a client-owned tool call for questions
  and updates and a verified client channel for incoming assignments.
  A local process started by a client may hold a request open while
  Brain Dongle checks it over SSH. Use a client-specific hook or API
  where needed. Check timeouts, cancellation and native answers.
  A waiting tool call alone cannot deliver a new job to an idle agent.
  Check documented versions and prove both paths offline for each client.
  Test [Claude channels](https://code.claude.com/docs/en/channels) and
  [Codex App Server](https://developers.openai.com/codex/app-server/)
  as candidates. Neither guarantees access to an arbitrary running tab.
  Respect organization restrictions. If a required path fails, report
  the gap before building around it. A mock or manual login cannot pass
  the end-to-end check.
- Distinguish **Visible**, **Can answer** and **Can take work** per
  session. A question needs its actual text, choices or free reply,
  request ID, revision, session and deadline from the connected client.
  A blocked pane alone is only a signal to look. If the client cannot
  expose a prompt, offer Herdr and explain why. No scraping or simulated
  input. Keep shell permissions in the native UI. A reply never grants
  command, publishing or Slack posting rights.
- Verify private channel message access for plain thread replies. Explain
  the broader subscription before enabling it. Drop unrelated events
  before logging or storing them. Reject shared channels, attachments
  and invalid selections. Verify that typed replies are allowed.
- Use one Slack thread per question. Label it clearly so Ryan knows that
  a choice or his first plain thread reply sends immediately. No mention,
  edit command or second confirmation. Verify Socket Mode, bot message,
  workspace, channel, thread, owner and current question. Ignore edits,
  bots, other users, replay and closed threads. Never use an old thread
  for a changed question. Preserve existing draft review for other actions.
- Bind each request and receipt to the actual client connection, separate
  from model-supplied fields. Do not trust text to name a job, session,
  operation or account. Store multiple open questions independently by
  session, request and revision, with an optional job link and no watch.
- Both screens claim the same revision once. Verify the company, box,
  login, account, session, request, checkout when relevant, allowed
  action and expiry again at the receiver. Bind each handoff to the exact
  target and reviewed text. A changed target or request needs fresh review.
  Record an attempt before sending and deduplicate by request ID at the
  receiver. If a receipt goes missing, show **Outcome unknown** and check
  the receipt without resending. Never redirect an answer after a handoff.

## Discovery and direct access

- Read existing Herdr sessions with the fixed Python helper over SSH.
  Use `herdr api snapshot` where available. During discovery never scan
  for repos, read pane contents or start a server. No GitHub
  login needed. Show agents without Git or session IDs, including two
  sharing a checkout. Derive checkout, branch and HEAD from the foreground
  folder or pane when possible. A changed commit updates the display.
  It never extends a previous grant.
- Follow company, verified endpoint, login, Herdr session, client kind
  and client session ID. Show waiting, working, idle, done and unknown.
  Distinguish a good empty result from a sleeping box, invalid response
  or missing Herdr socket. On a missed read show last success, exclude
  stale rows from totals and block actions until a fresh read.
- Enter opens details. **Open in Herdr** rechecks a unique live match.
  Follow moves. Refuse a replacement or ambiguous match. Never target by
  pane or name alone, force a takeover or simulate input. Offer a verified
  SSH login for manual selection when direct attach cannot work.
  Restore the terminal and selection on detach or failure.

## Data and access

- Require one company per approved SSH login. Check conflicts across
  watches and boxes, including aliases for the same key and login.
  Never infer rights from collection or Git. Revoke across both stores.
- Filter on the box and validate again on receipt. Use fixed operations
  and bounded structured data. Strip terminal controls. Default to IDs,
  status, locations and permitted Git facts. Keep labels, short updates,
  questions, history and sending under separate company permissions.
  Exclude raw terminal output, transcripts, path-based session references,
  secrets and arbitrary metadata. Keep private fields out of logs.
- Enforce display, storage, audience, expiry and Slack archive limits on
  the full payload. Off sends nothing. Alert-only carries no detail or
  controls. Preserve the existing watch review and delivery rules.
  Include background polling on Brain Dongle in setup. Verify the bot
  and poller before promising away-from-desk delivery.
- Use a new migration and local PostgreSQL. Store the latest permitted
  roster per box independently from watches. Support pause, resume after
  a fresh read, removal and company revocation. Discard late results.
  Expiry or revocation stops access and purges content including copies
  in drafts and jobs. Keep data out of search, learning and model calls.

Inspect boxes with `bdongle console list` and job history with
`bdongle console jobs`. Example local queries follow.

```sql
select id, state, status, last_success, expires from console_box;
select id, jsonb_array_length(roster) as agents from console_box;
select id, state, expires from console_job;
select job, kind, occurred from console_job_event order by job, occurred;
```

## Verification

Run `seshat feature verify console-roster --json` in the Nix shell.
The [examples](acceptance.py) use disposable PostgreSQL. They replace
SSH resolution, host verification and roster reads, exercise the remote
helper with fake Herdr and Git, and drive the shared service with a fake
receiver. The `plan_start` examples exercise project selection before
any action. The caller supplies verified workspaces, a lookup limited
to the box's code folder and a way to read Ryan's default client. Only
a matching unfinished start may supply pending tabs. Keep comparisons
separate from `make check`.

First extend `make demo-console` with the two screens above. Keep
`make demo` working. Try 80×24 and 48×22. Then test these cases with
fake services and disposable profiles before private use.

- Decline and repeat setup. Change the alias, key, login and billing
  account separately. Test one mixed login, no Git and an old watch.
  Check that no work reaches another company, account or central model.
- Run Start work against an empty session and a custom workspace. Check
  the exact tab order, untouched Work shell and one planning prompt.
  Try a busy planner, a renamed Orchestrator, missing config, missing
  Seshat and a stopped server. Reject an escaping path and a forged Slack
  request. Interrupt after each step, including before the caller saves
  a new ID. Retry and race two starts. Try a client with write access
  that cannot enforce read-only planning.
  Confirm one workspace, one planner and no code changes before approval.
- Move Planner, rename Watch and open another tab. Check that Watch
  stays visible without counting as an agent. Try a named session,
  unavailable Seshat, two worktrees and another project without Seshat.
  Test stale selection, a reused pane and interrupted attach.
- Cover four repos. Reuse a running reviewer, enable another, flag one
  missing tool and leave one off. Repeat PR #42 across repos. Restart,
  duplicate the event with another ID and push a new commit. Expect one
  review per selected revision. No automatic posts or stopped watchers.
- Exercise both real client integrations with fake peers. Walk through
  assignment, a question while the TUI is closed, a native answer racing
  Slack, a second question, feedback changes and a follow-up after posting.
  Test concurrent handoffs, rejection, lost receipts, expiry and revocation.
  Check both screens and storage after restart. Have separate reviewers
  check the code, tests, SSH trust, billing, logs and outbound data.
- No live tests in this PR. Before use, Ryan checks noninteractive SSH
  access to the same Herdr sessions, authorized Slack scope and synthetic
  delivery on each client, including a stale request and lost receipt.
