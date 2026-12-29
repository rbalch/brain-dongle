# Reply to an agent in private Slack

Box discovery leaves Slack off. A connected client needs a separate
company grant for questions and replies. Keep Slack off until you have
permission for the destination and its archive. Slack can keep a copy
after local expiry. The console cannot erase that copy.

Before subscribing, review the scope. Slack sends the bot messages from
**every private channel it has joined** when you enable
[`message.groups`](https://docs.slack.dev/reference/events/message.groups/).
Use a dedicated app and a private channel with just you and the bot.
The bot needs `groups:read`, `groups:history` and `chat:write`. The
[history method](https://docs.slack.dev/reference/methods/conversations.history/)
lets it check the original prompt before accepting your answer.
Use Socket Mode with interactivity enabled. Keep tokens in the existing
private secrets file. Never paste them into a grant.

With a review grant, the bot sends each question in its own thread.
The first valid button or plain reply sends immediately. A numbered
button sends the corresponding choice. A question can disable typed
answers. For a proposed review, Yes accepts the proposal, No rejects it
and other text requests changes. None of these actions publishes a
review or grants a shell permission. Watch drafts still use their own
[review controls](agent-console.md).

An alert has no details or controls. If the bot loses a posting
receipt, check the console. The poller will not post a second copy.
Changed, closed and expired questions reject replies even if Slack
still displays their buttons.

Before relying on this away from the console, verify the connected
client, the poller and the running Socket Mode bot with a synthetic
question. Check one answer from the owner, an expired thread, a second
reply and a missing receipt. The app token alone cannot prove the bot
is running.

## Turn on delivery

Run `bdongle slack serve` on Brain Dongle under the account that can
reach the approved SSH logins. If the NixOS Slack service already runs
this command, use that instance. Check that it has the updated package
and can read the same SSH settings as the console.

Use the ID from `bdongle console list`. Run `bdongle console phone 1 review`
to review the destination and allow replies on box 1. Use `alert` for
a generic alert or `off` to stop forwarding. The worker checks due
boxes every five seconds. Each box schedules a read every minute.
The bot polls only connected boxes with an active phone grant for its
workspace, channel and owner. Existing watch timers stay separate.

Setup and `bdongle console list` report a recent poll only for a
connected Socket Mode session that finished checking its boxes within
30 seconds. A sleeping box can make this check fail. Slack event
subscriptions still need the private reply test above.

## Start a plan or publish a review

Enable [Planner settings](console-roster.md) separately. With a review
or posts grant, send one new message in the approved private channel.
For example, `start acme-dev catalog Update prices` starts a read-only
plan. Use lowercase `start`, the exact SSH name and the project name.
The bot checks the original message and ignores edits, thread replies
and messages a minute old. Use Boxes to choose between matches.

Use `bdongle console phone 1 posts` only if you want to approve public
GitHub reviews from Slack. Check the destination, account, commit and
full review. **Yes** accepts a draft. Only the separate **Post** button
publishes it. A text reply cannot publish. After a confirmed post, you
can send one follow-up to the same session while the proposal and
thread remain current. If a receipt goes missing, check the Inbox and
GitHub before taking any further action.
