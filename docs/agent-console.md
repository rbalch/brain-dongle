# Agent console

Try `make demo-console` first. It uses fake data and sends nothing.
At 80×24 the Inbox shows six previews. Press **c** for 18 rows.
Use **[** and **]** to page, **Enter** for details, **Esc** to go back
and **1–3** for Inbox, Agents and Boxes. **?** shows examples.
`make demo` still opens practice.

## Before setup

Use an owner-only local PostgreSQL database and a private terminal.
Run `bdongle db migrate` after upgrading. No collection host gets a watch.
A user who controls this database or can run the CLI as its owner can make
decisions. Keep both forms of access private.

Check each company's rules for the settings below, including host names,
account IDs, the checkout path, PR, session and thread references. These
settings live in PostgreSQL until cancellation, revocation or expiry.
Check backups, terminal recording, SSH audit logs, agent transcripts, hooks
and downstream collection separately. Do not register the box if its policy
forbids these copies. Console tables feed neither search nor training.

For SSH aliases, live projects, planning and optional client delivery,
follow [Add a box](console-roster.md). The rest of this page covers
file-based watches. Each watch has its own grant.

## File-based watches

Use a real host name, the SSH login and a separately verified Ed25519
public host key without the trailing comment. The console uses OpenSSH
with a temporary known-hosts file, strict checking and no SSH config
aliases. It expects the usual local keys or SSH agent. It never sends
keystrokes to a pane. The remote account needs Python 3, Git and an
authenticated GitHub CLI on its noninteractive path. Verify the GitHub
login on the box. Use a github.com origin and a PR from that repo.
A changed branch, commit, account or key requires a new review.

## Approve a watch

Keep this synthetic example outside Git. Replace every example identity,
the placeholder public key, the head and the end time. Use a short end
time and start with a single check.

```toml
reads = ["check"]
interval_seconds = 60
once = true
until = 2030-01-01T12:00:00Z

[target]
company = "acme"
host = "dev.acme.invalid"
host_id = "ssh-ed25519 REPLACE_WITH_VERIFIED_PUBLIC_KEY"
user = "worker"
account = "acme-dev"
remote = "acme/payments"
worktree = "/work/payments"
branch = "fix/upgrade"
head = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
pr = 42

[policy]
display = "status"
retain = "status"
model = false
phone = "off"
```

```sh
bdongle console setup /private/watch.toml
bdongle console poll
bdongle console list
bdongle console
```

Setup shows the exact settings before you type `approve`. The first poll
checks access. List shows the last successful read and the limits on the
box. A missed read leaves status unknown. Check runs, merge and deployment
are separate. The console has no deployment feed.

For repeat reads set `once = false`. Run `bdongle console poll` from an
owner timer on Brain Dongle, for example once a minute, even with the
terminal closed. It claims each due watch once and skips missed intervals.
Keep the timer running for expiry cleanup. Each list, poll or console refresh
purges expired content. No action can use an expired grant. Only the
anonymous attempt ID, item number, revision, time and outcome survive.
Expiry cannot remove prior Slack deliveries or copies outside this database.

Use the watch number from `list` with `bdongle console pause 1` and
`bdongle console resume 1`. Resume keeps the deadline and requires a fresh
read. Use `bdongle console cancel 1` to delete one watch or
`bdongle console revoke 1` to remove **all** watches for its company.
To change a policy revoke first, then review a new file. Keep the same
policy across the company's boxes. File edits never change a grant.

## Add an agent or thread

Add `"question"` or `"thread"` to `reads` and add the matching fields
below to the original file. Keep only the tables you need. Review each
new grant before polling.

```toml
# Add these keys inside [target] for a question
agent = "Claude"
session = "0f6df00b-1c65-4814-b83b-2af23650d38e"
question = "request-1"

# Include this table for a company thread
[thread]
workspace = "TACME"
sender = "UWORKER"
channel = "CRELEASE"
ts = "1700000000.000001"
pr_remote = "acme/payments"
pr = 42
```

Use Herdr with its agent list available to the SSH user. A matching live
session and checkout can supply status. A transcript cannot. A duplicate
match needs local review. Open a live row and pick **SSH** for a verified
login. Use Herdr or the native client there for direct control.

Only enable full content if both temporary display and storage through
expiry are allowed. Set `display = "full"` and `retain = "full"` in
`[policy]` to keep task, question, result, thread text and draft history.
Either value at `"status"` keeps text on the company machine. The console
uses manual review when it cannot store the full action safely.
Leave `model = false`. No model runs in this flow.

**Agent delivery** requires `agent_write = true` under `[policy]` and an
existing trusted client that implements the contract below. Stock terminal
access alone cannot deliver an answer. Keep the flag off until you verify
the client. Watch setup installs no package, service or script.

**Company Slack** uses the approved user token in
`BDONGLE_COMPANY_SLACK_TOKEN` on the company box only. Verify access to
`auth.test` and `conversations.replies`. The thread must contain the full
GitHub PR URL. The latest teammate message supplies context. Threads
requiring more than one 15-message page need manual review. Choose
**Reply** to create a separate draft. Sending also requires `reply = true`
in policy and a token that reports `chat:write`. Check the sender,
workspace, channel, thread and exact text. Keep read-only drafts for
manual use. Evidence over 2,000 characters per field precludes automatic
delivery.

## Review in either place

In the terminal open a request, scroll through the whole review, press
**Tab**, use arrows and press **Enter** to choose. Ask and Edit create a
new revision. Later suspends it until Review. Deny closes that proposal.
Only Approve sends. Check **Outcome unknown** with the Receipt action or
`bdongle console receipt 1` using the item number. A missing receipt stays
unknown. Inspect the native client before taking any further action.

For personal Slack use the existing Socket Mode bot with interactivity and
app mentions enabled. Configure the same database and bot secrets for
`bdongle slack serve` and the poll timer. Use a private channel and confirm
its membership, retention and workspace. The bot's status user list grants
no decision rights. Put the exact decision owner in the watch.

```toml
[personal]
workspace = "TPERSONAL"
channel = "CDECISIONS"
user = "UOWNER"
```

Set `phone` in `[policy]` to `"alert"` for a generic notice or
`"review"` for a decision thread. Either setting permits the generic notice.
The channel must equal `slack_channel`. Detailed review also requires full
display and retention plus `audience = true` and `archive = true` for the
**entire** payload, including IDs, target, evidence, draft and controls.
Otherwise use the terminal. A lost post receipt leaves the decision local.

Reply in the thread with a mention such as
`@bot edit 1.1 Check the migration and report back.` using the shown
item and revision. Check the new message before clicking Approve.
Edits disable previous buttons. An acknowledgement means the agent received
the instruction. Check its later result separately.

## Contract for a company client

The company supplies and verifies any `bdongle-agent` executable on its
trusted path. Each invocation reads one JSON object on stdin and returns
one JSON object on stdout. Use no shell interpolation, logs or automatic
retries. The verbs below are fixed.

- `inspect` takes the target object. Return that exact verified `target`,
  `protocol` equal to `bound-question-v1`, `state` equal to `waiting`,
  `working` or `idle`, and `kind` equal to `instruction` or `answer` only
  where safe. Optional text keys are `task`, `question_text` and `result`.
  Never advertise permission prompts as questions.
- `deliver` takes `protocol`, `target`, `kind`, `request_id`, `deadline`
  (Unix seconds) and exact `text`. Atomically check the current account,
  worktree, revision, session, live question, kind, deadline and action
  limits. Deduplicate the request ID. Accept just this instruction or
  answer. Require separate approval for code changes, publication or
  replies. Return the same `request_id` and `status` of `received` or
  `changed`. Refuse when the checks cannot hold.
- `receipt` takes `target` and `request_id`. Look up the existing receipt
  without acting. Echo the ID with `status` of `received` only on proof.

## Inspect local state

```sql
select id, state, status, last_success, due, expires from console_watch;
select id, watch, kind, revision, state from console_item;
select item, revision, actor, action, decided from console_decision;
select item, revision, started, outcome from console_attempt;
```

Before enabling a company, check an offline box and a revoked account
without sending work. Confirm that status stays unknown on failure, other
companies stay separate and unverified clients offer manual control only.
