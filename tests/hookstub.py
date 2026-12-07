"""A stub `curl` for testing the session-start hook scripts."""

import os
import stat
import subprocess
from pathlib import Path

STUB_CURL = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_DIR/argv"
prev=
for a in "$@"; do
  case "$prev" in
    -H) case "$a" in @*) cat "${a#@}" >> "$STUB_DIR/headers" ;; *) printf '%s\\n' "$a" >> "$STUB_DIR/headers" ;; esac ;;
    --data-binary) if [ "$a" = "@-" ]; then cat > "$STUB_DIR/stdin"; fi ;;
  esac
  prev=$a
done
echo '{"stub":true}'
exit "$STUB_EXIT"
"""


def stub_curl(tmp_path: Path, exit_code: int = 0) -> dict[str, str]:
    """A curl that records argv, every -H (reading `@file` ones now), and stdin only for `--data-binary @-`."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'curl'
    stub.write_text(STUB_CURL)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return {
        **os.environ,
        'PATH': f'{bin_dir}:{os.environ["PATH"]}',
        'BDONGLE_TOKEN_FILE': str(tmp_path / 'token'),
        'STUB_DIR': str(tmp_path),
        'STUB_EXIT': str(exit_code),
    }


def run_hook(hook: Path, env: dict[str, str], body: str = '{"cwd":"/x"}') -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['bash', str(hook)], input=body, capture_output=True, text=True, env=env, timeout=20, check=False
    )
