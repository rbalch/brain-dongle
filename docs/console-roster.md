# Add a box and connect selected sessions

Try `make demo-console` at 80×24 and 48×22. The demo uses fake data
and sends nothing. `make demo` still opens practice.

1. Press **p**, open Payments, press **g**, type a goal, then press
   **Enter** and **y**. Check the destination. Press **s** for the
   phone preview and **r** to answer. Use **v** for feedback, **e**
   to edit, **y** to accept and **a** for the separate posting step.
2. From the project list, use **End** and **Enter** for the empty box.
   Give it a goal with **g**. Check the preview and confirm. Look for
   Work, Planner, Seshat and Watch in that order.

## Register one SSH login

Read the [storage and access notes](agent-console.md#before-setup).
Run `bdongle db migrate` on Brain Dongle after the upgrade. Check the
SSH endpoint and host key independently and set up your usual
`known_hosts`. The console reads OpenSSH config, requires strict key
checks and pins the login and key. Give each login one company. The
remote noninteractive path needs Python 3, Herdr and Git for checkout
details. Use the default Herdr session for delivery.

Run `bdongle console`, press **3** for Boxes and **a** to add a box.
Or run `bdongle console setup acme-dev`. Check the resolved login, enter
the company and review the 30-day grant. It covers IDs, locations,
agent states, Git facts and Seshat counts. It gives no permission to
send work. The console keeps the latest roster in local PostgreSQL.

Press **r** to refresh. The console checks due boxes every minute.
Use `bdongle console poll` for one pass or `bdongle console list` for
IDs, access and last contact. A failed read makes the roster stale.
A successful read with no agents leaves a usable box.

Use **1** for Inbox and **2** for Agents. Press **p** to group by
project. Open a row with **Enter**, then use **Tab**, arrows and
**Enter** to pick an action. **Open in Herdr** checks the live target
and opens a verified SSH login. Choose the session there. The console
never types into an existing pane.

## Give work and answer questions

Choose **Connect** in Boxes or run `bdongle console connect 1`, using
your box ID. Add `--labels` only if workspace and tab names may leave
the box. Review permission for questions, short updates, delivery and
selected job history. Check the company's rules for client logs and
model use. The filters catch common credentials but cannot identify
every secret. Keep secrets out of labels, prompts and updates.

The console writes `bridge.py`, `client.py` and `grant.json` under
`~/.local/share/brain-dongle/console/` on that login. It uses a private
socket. It leaves ordinary tabs alone. From a Herdr tab at a Git root
on the box, run one of these commands.

```sh
python3 -I ~/.local/share/brain-dongle/console/bridge.py Claude plan
python3 -I ~/.local/share/brain-dongle/console/bridge.py Codex plan
```

These sessions use Claude JSON streams or Codex App Server. Restart
them after a connector upgrade. **Billing may differ from the box
owner.** Work uses the account signed in there. Missing or different
billing details only trigger a warning. The console still checks the
host, login, checkout, client connection and request. A GitHub posting
account change requires fresh review.

Use `plan` for read-only planning. Use `work` only after approval to
change files. Claude adds Edit and Write to Read, Grep and Glob.
Codex uses its workspace write sandbox with network access off. See
[client limits and offline checks](console-probes.md). The console
cannot approve shell permissions.

Refresh Agents, choose an idle connected session and select **Give
work**. Read the entire draft and destination before sending. A
receipt confirms delivery. The client can send a short update, ask a
question or propose feedback. The planner instructions ask it to
return the plan through `ask_owner`. If it only writes a final message,
the console cannot show it. It never reads terminal output or transcripts.

Answer in Inbox, at the connector with `show` and the displayed reply
instructions, or through [private Slack](console-phone.md). The first
valid answer wins. Check a missing receipt before trying again.
Choose **Track job** to keep history. Press **j** for Jobs and **n**
to start tracking. Check the destination and draft before handing work
to another agent at the same company. Use `bdongle console jobs` to
inspect history.

## Start a project from a goal

In Boxes choose **Planner settings**. Pick Claude or Codex for the
box or a project. Set the code folder if it differs from `~/code`.
Only type `boot` to allow an explicit start to bring up a stopped
default Herdr session. Launch requires Herdr 0.8.2 with protocol 20.
Keep saved layouts off for unattended startup.

Choose **Start work** from a project or box. Enter a project name
when prompted. **Enter on the goal starts planning.** The console
checks existing workspaces first, then direct children of the code
folder. It never clones a repo or switches to another client on failure.
A fresh workspace has an untouched Work shell, a read-only Planner,
a Seshat tab and Watch with progress or an explanation.

Check a busy or ambiguous workspace in Herdr. For an interrupted
start, try the same checkout and goal to check the receipt and resume
known steps. If the console cannot prove which change succeeded it
leaves the partial layout for inspection. Approve implementation
separately under the repo's usual rules.

## Review pull requests

Press **f** for all projects or choose **PR feedback** on a project
or box. Type `preview`. Check the company, GitHub login, repo, root
AGENTS file status, existing coverage and connected read-only reviewer.
Verify independent watchers yourself. Labels may reveal overlap but
cannot prove that a watcher is absent. Keep existing watchers running.

Type `approve 1` for option 1 or `approve all` for the listed choices.
Choose one reviewer per repo. Use `pause ID`, `resume ID` or `remove ID`
with a coverage ID. Check the menu for each revision's outcome.

The box needs an authenticated GitHub CLI for github.com. Polling
checks open, non-draft PRs from the same repo. It can send one new
review per covered repo per pass. The prompt including the diff must
fit in 4,000 characters. Review unsupported changes manually. A new
head retires the old draft. An unknown outcome needs a receipt check.

Accepting a draft publishes nothing. Open the accepted proposal in
Inbox. Check the exact text, account, PR and commit before typing
`post`. Check the receipt before following up. Slack publication
requires its own [grant and button](console-phone.md#start-a-plan-or-publish-a-review).

## Stop or remove access

Use the box ID from `bdongle console list`. Run `bdongle console pause
--box 1` to suspend access or `bdongle console resume --box 1` to
refresh within the grant. While active, `bdongle console connect 1
--undo` removes the connector files it owns and purges related
questions, jobs and reviews. It refuses changed scripts. Look up the
new read-only ID. Check interrupted launch markers on the box separately.
Removal leaves tabs and independent watchers running.

Use `bdongle console cancel --box 1` to remove one local grant or
`bdongle console revoke --box 1` to revoke the whole company, including
file-based watches. Expiry purges local data on the next access. These
actions cannot recall Slack messages or remove remote files.

Before private use, check SSH access to the same Herdr session, client
sign-in, Slack permissions, archive rules and bot status. Try synthetic
goals and replies on each client. Check a stale request, a lost receipt,
a duplicate reply and a second company. Confirm that no action crosses
boxes and that an offline box stays unknown.
