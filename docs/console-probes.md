# Check the local client connections

Run these checks from the worktree on Linux with Claude Code and Codex
on the path. They need user and network namespaces. They create temporary
profiles, start the installed clients and answer model requests on loopback.
They use no real credentials. Run them separately from the project tests.

```sh
nix develop -c unshare --user --map-root-user --net sh -ec '
  ip link set dev lo up
  uv run python scripts/console_probe.py codex
  uv run python scripts/console_probe.py claude
  uv run python scripts/console_codex_account.py
'
```

The [Codex App Server](https://developers.openai.com/codex/app-server/)
check starts an idle, read-only thread. It sends a goal in a new turn,
checks the thread and turn on the tool request and returns the answer.
The local peer checks the tool result against the call ID.

The [Claude channel](https://code.claude.com/docs/en/channels-reference)
check sends a notification from a local MCP server. This offline run saw no
channel delivery before the direct turn. It cannot test interactive
channels with feature flags and authentication. Custom channels need an interactive
confirmation and may need organization approval. The check sends a second
turn through the same Claude process over JSON streams. It verifies the
session ID, the MCP question and the resulting tool answer.

These checks cover connections opened with the client. They cannot attach
to an ordinary terminal session or prove which company pays for a live
request. Leave ordinary tabs alone. Require a verified
login and session. Warn on missing or different billing details. Ryan
may have chosen a different account on purpose.

## What the checks leave open

With Codex 0.180.0 the local provider returned no account. With Claude
Code 2.1.357 the fake API key counted as a login, but neither auth status
nor session initialization supplied an organization ID. A login flag,
an email address or a company label cannot identify the payer.

The second Codex check uses two synthetic ChatGPT profiles and a local
provider that requires authentication. It reads the active workspace
from `accountSession/list` before each turn and tool answer. It checks
the account header on both requests. Changing the profile on disk left
the running session on the first workspace. After restart the probe saw
the second workspace and withheld the goal. This does not verify an
account switch during a token refresh.

Both clients ignored a competing tool reply and resumed after interruption
without using a late answer. Claude enforced its one-second tool timeout.
The Codex probe uses a 200 ms deadline in the tool host. A native terminal
answer racing a remote one and receipt recovery across disconnects still
need separate checks.

## Test the opt-in connector

In the same network namespace, run both modes through setup, delivery,
a question, a follow-up and removal.

```sh
nix develop -c unshare --user --map-root-user --net sh -ec '
  ip link set dev lo up
  uv run python scripts/console_bridge_probe.py plan
  uv run python scripts/console_bridge_probe.py work
'
```

These checks use separate profiles outside the checkout. Keep the
Codex profile outside the worktree. The connector checks the active
provider, working folder and write permissions. It refuses project
config, hooks, apps, plugins, notification commands and enabled MCP
servers that could change the scope of the work. Run an ordinary
session for setups outside these limits.

The account switch experiment above measures what the API reports.
The connector always warns that the signed-in account may differ from
the box owner. Neither a missing billing ID nor a deliberate change
blocks work on the same approved login and session.

## Check a fresh project

Run this separately with Herdr 0.8.2 and Git on the path.

```sh
nix develop -c unshare --user --map-root-user --net sh -ec '
  ip link set dev lo up
  uv run python -B scripts/console_launch_probe.py
'
```

Expect one Work, Planner, Seshat and Watch tab and a receipt from the
fake planner. The test uses a temporary checkout and Herdr server. It
does not prove that an SSH login can reach your own session.
