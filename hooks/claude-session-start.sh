#!/usr/bin/env bash
# Claude Code SessionStart hook: ask braindongle for this session's lessons. Never blocks the session.
token=$(cat "${BDONGLE_TOKEN_FILE:-$HOME/.config/bdongle/token}" 2>/dev/null) || exit 0
remote=$(git -C "${CLAUDE_PROJECT_DIR:-.}" remote get-url origin 2>/dev/null)
curl -sf -m 3 -X POST "${BDONGLE_URL:-http://brain-dongle:8765}/prime?tool=claude" \
  -H @<(printf 'Authorization: Bearer %s\n' "$token") -H "Content-Type: application/json" \
  -H "X-Git-Remote: $remote" -H "X-Host: $(hostname)" --data-binary @- || true
exit 0
