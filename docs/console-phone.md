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
