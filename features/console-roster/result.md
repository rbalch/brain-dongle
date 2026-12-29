# Console roster result

An approved SSH login now shows its Herdr projects and live agents.
Selected Claude and Codex sessions can receive work, ask questions
and propose PR reviews. Owners can start a plan, track a job, hand it
off within a company and use a private Slack thread while the console
is closed. Public posting requires a separate decision.

## Choices made

- Ryan chose opt-in connections at launch. Leave ordinary sessions
  visible and untouched. Use verified SSH for manual Herdr selection.
  The offline Claude channel trial could not confirm delivery. Use
  JSON streams for Claude and App Server for Codex.
- Ryan expects the box login to use its owner's account. Always warn
  about billing. Missing or different model billing details never
  stop delivery. Keep all host, login, checkout, client, request and
  GitHub identity checks. Never switch boxes or providers.
- Use a 30-day discovery grant. Ask separately for connection, labels,
  planning, PR coverage and private Slack access. Use the existing
  Socket Mode service for background delivery.
- Leave uncertain sends and partial starts for receipt checks. Never
  replay a send just because a connection failed.

## Checks and limits

The approved comparison went from 30 failing examples to 30 passing.
The original account example tests a fake receiver that refuses a
change. Separate connected tests cover Ryan's warning-only choice.
The project checks skip two probes that run inside another test.
Earlier runs exposed a missing migration expectation, now fixed,
and intermittent approval setup failures that passed on retry.

Independent reviews covered behavior, tests, access, logs and outbound
data. Regression tests cover changed prompts, stale Slack threads,
lost receipts, duplicate starts, cross-company routing and common
credential formats in messages, paths, branches and labels. The new
approval check compares the whole prompt,
including choices, expiry and reply rights.

Both installed clients exchanged goals and answers with fake peers in
both modes. A separate Herdr run created the four tabs once with a fake
planner. No live company, Slack, GitHub review or model tests ran.

Use the [setup guide](../../docs/console-roster.md) for demo steps,
limits and private checks. Launch supports Herdr 0.8.2 and the default
session. Planners must use the owner tool to show a plan. Review
coverage supports short, same-repo GitHub changes. Check independent
watchers by hand. Before use, verify SSH, client login, Slack audience
and archive, stale requests and receipt recovery with synthetic data.

## PR #236 follow-up on background refresh

Ryan asked whether slow runners caused the CI failures. Both failed
tests passed locally with trust authentication and failed on the same
disposable PostgreSQL server with password authentication. Psycopg
omits the password from `conn.info.dsn`. The worker failed to connect
before it could start the fake box read.

The worker now opens its own connection with the original settings.
Keep the existing timeouts. The two new regression cases cover opening
the terminal directly and after setup. Both failed before the fix.
All 45 focused tests passed with four workers under each authentication
method. These checks supplement the original 30 examples.
