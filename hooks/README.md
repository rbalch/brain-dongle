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
