# Agent hooks

Scripts an agent tool runs at session start to ask the braindongle server (`bdongle serve`) for lessons.

- `claude-session-start.sh`: Claude Code SessionStart hook. Reads the hook JSON on stdin, posts it to
  `/prime?tool=claude`, and prints the reply (`hookSpecificOutput.additionalContext`) for Claude to add to context.
  It exits 0 in every case, so a down server never blocks a session.

## Claude Code

Add to `~/.claude/settings.json`:

    {
      "hooks": {
        "SessionStart": [{"hooks": [{"type": "command", "command": "bash /path/claude-session-start.sh", "timeout": 5}]}]
      }
    }

Claude Code sets `CLAUDE_PROJECT_DIR` for hooks; the script reads the git remote of that directory (the current
directory when it is unset). The token goes to curl through a file descriptor, so it never shows in `ps`.

## Token and URL

- The token file is `~/.config/bdongle/token` (override with `BDONGLE_TOKEN_FILE`). Mode 600, one line, the same
  value as `serve_token` in the server's secrets file. With no file the hook does nothing.
- The server URL is `http://brain-dongle:8765` (override with `BDONGLE_URL`, for example `http://localhost:8765`
  through a tunnel).
