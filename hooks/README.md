# Agent hooks

Scripts an agent tool runs at session start to ask the braindongle server (`bdongle serve`) for lessons.

- `claude-session-start.sh`: Claude Code SessionStart hook. Reads the hook JSON on stdin, posts it to
  `/prime?tool=claude`, and prints the reply (`hookSpecificOutput.additionalContext`) for Claude to add to context.
  It exits 0 in every case, so a down server never blocks a session.
- `codex-session-start.sh`: the Codex SessionStart hook. The same as the Claude one with `tool=codex`; it reads the
  git remote of its own working directory.
- `pi/braindongle.ts`: a pi extension. On `session_start` it posts to `/prime?tool=pi`; on every
  `before_agent_start` it appends the returned text to the system prompt. Failures are silent.

## Claude Code

Add to `~/.claude/settings.json`:

    {
      "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "bash /path/claude-session-start.sh", "timeout": 5}]}]
      }
    }

Claude Code sets `CLAUDE_PROJECT_DIR` for hooks; the script reads the git remote of that directory (the current
directory when it is unset). The token goes to curl through a file descriptor, so it never shows in `ps`.

## Codex

Add a second entry beside any existing SessionStart hooks in `~/.codex/hooks.json`:

    {
      "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "bash /path/codex-session-start.sh", "timeout": 5}]}]
      }
    }

Codex asks you to trust a new hook: approve it with `/hooks`. The git remote comes from the hook's working
directory, which should be the session's (unverified until run in a real session).

## pi

Copy or symlink the extension, then start pi:

    ln -s /path/hooks/pi/braindongle.ts ~/.pi/agent/extensions/braindongle.ts

It needs only Node's standard library. `BDONGLE_URL` and `BDONGLE_TOKEN_FILE` work as below.

## Token and URL

- The token file is `~/.config/bdongle/token` (override with `BDONGLE_TOKEN_FILE`). Mode 600, one line, the same
  value as `serve_token` in the server's secrets file. With no file the hook does nothing.
- The server URL is `http://brain-dongle:8765` (override with `BDONGLE_URL`, for example `http://localhost:8765`
  through a tunnel).

## Codex approval observations

Use this only on an enrolled personal host running the local Codex CLI. Keep the sandbox and managed
policy in place. Bash `PreToolUse` and `PermissionRequest` leave the normal prompt in control.
Only `PermissionRequest` sends an observation. It ignores the transcript and discards the server reply.
The same request ID survives a delivery retry.

1. On brain-dongle, run `bdongle db migrate`. Enable `services.bdongle-ingest.approvals` on NixOS
   or set `approvals_enabled = true` in the server TOML. Configure `decision_url` and `decision_model`.
   Reach the local model through an authenticated tunnel to a loopback listener or verified HTTPS.
2. On brain-dongle, run `bdongle approvals enroll --host demo`. Confirm the host and file path.
   Copy only the issued file to the personal host over authenticated SSH. Keep its directory mode 0700
   and the file mode 0600. Use `--credential-file` to choose a different absolute path.
3. On the personal host, use a verified HTTPS origin or a numeric loopback address. For a remote
   daemon, use an authenticated SSH forwarding session to its loopback listener. Point both ends at
   the intended ports. Plain LAN HTTP cannot carry approval observations.
4. From the trusted bdongle installation on the personal host, run
   `bdongle approvals setup --host demo --client codex --url http://127.0.0.1:8765`.
   Merge the printed entries into the user hook config. Keep `approvals_reviewer = "user"` where
   managed policy allows, and trust the exact commands in `/hooks`. The supplied
   `codex-approval.sh` wrapper can also invoke the same hook using the printed environment settings.
5. Send a synthetic Bash permission request from the project as described below. On brain-dongle,
   run `bdongle approvals trust --host demo --project /path/on/demo` and compare the Git common
   directory and normalized origin shown before confirming. Then run
   `bdongle approvals mode observe --host demo --project /path/on/demo`. Trust follows linked
   worktrees with that same Git common directory and origin. A new clone has a different identity.
   Future live approval could let changed project scripts run with the command's privileges.
6. Run `bdongle approvals doctor --host demo --reviewer user` on brain-dongle after you have seen
   the normal user prompt. Pass the hook URL with `--url` if different from the default.
   Doctor reports the last authenticated request and your report of the fallback. Click matching and
   live mode are unavailable.

Keep the separate approval credential out of the SessionStart token file, repository files and
command arguments. The server master bearer stays on its existing routes. Keep full observations
in private Postgres and the local model. To revoke the host and its project trust, run
`bdongle approvals remove --host demo` on brain-dongle and follow the printed file and hook cleanup.

### Optional post-release Codex check

Use a temporary personal Git repo with a synthetic origin. Install the user hooks, open the repo
in local Codex, and have it request permission for a harmless synthetic Bash command such as
`printf '%s\\n' synthetic-observation`. Use a request that the current sandbox already requires
you to review. Check that the normal prompt still appears. Confirm in
`bdongle decisions list --kind approval` and `bdongle decisions show ID` that the enrolled host,
execution directory and exact command appear and the prediction abstains. Repeat from a linked
worktree after trusting the first one. Check that stopping the tunnel leaves the prompt in control.

The local Bash directory field follows the
[Codex 0.178.0 input builder](https://github.com/openai/codex/blob/rust-v0.178.0/codex-rs/hooks/src/events/permission_request.rs).
Use local CLI sessions for this check. Remote execution can report the local hook directory,
so it cannot establish the command's execution path. The check confirms observation only.
