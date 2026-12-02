"""Pull a host's tool session trees into the inbox with rsync, locally or over ssh. Read-only on the host side."""

import json
import os
import re
import shlex
import subprocess
import tempfile
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg

from brain_dongle import __version__

# source name -> path relative to the pulled home (trailing slash: rsync copies the directory's contents)
DIR_SOURCES = {
    'claude': '.claude/projects/',
    'codex': '.codex/sessions/',
    'pi': '.pi/agent/sessions/',
}

SSH_OPTIONS = (
    'BatchMode=yes',
    'ConnectTimeout=10',
    'ServerAliveInterval=15',
    'ServerAliveCountMax=4',
    'ControlPath=none',
)
REG_COUNT = re.compile(r'^Number of files:.*\breg: (\d+)', re.MULTILINE)


@dataclass(frozen=True)
class Target:
    """Where a host is pulled from: brain-dongle's own home, or `[user@]host[:port]` over ssh."""

    host: str | None = None  # None means local
    user: str | None = None
    port: int | None = None

    @property
    def is_local(self) -> bool:
        return self.host is None


def parse_target(text: str) -> Target:
    """Parse a validated config `pull` value ("local" or ssh://[user@]host[:port])."""
    if text == 'local':
        return Target()
    parts = urlsplit(text)
    return Target(host=parts.hostname, user=parts.username, port=parts.port)


@dataclass
class PullResult:
    status: str  # ok, failed or unreachable
    sources: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str | None = None


def first_error_line(stderr: str) -> str:
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return next((line for line in lines if not line.startswith('rsync error:')), '')


class Puller:
    def __init__(self, inbox: Path, conn: psycopg.Connection | None = None) -> None:
        self.inbox = inbox
        self.conn = conn

    @staticmethod
    def ssh_command(target: Target) -> str:
        argv = ['ssh']
        for option in SSH_OPTIONS:
            argv += ['-o', option]
        if target.port is not None:
            argv += ['-p', str(target.port)]
        return shlex.join(argv)

    def rsync_argv(self, host: str, target: Target, source: str) -> list[str]:
        relative = DIR_SOURCES[source]
        if target.is_local:
            src = f'{Path.home()}/{relative}'
            ssh: list[str] = []
        else:
            who = f'{target.user}@{target.host}' if target.user else str(target.host)
            src = f'{who}:{relative}'
            ssh = ['-e', self.ssh_command(target)]
        dest = f'{self.inbox / host / source}/'
        return ['rsync', '-rt', '--mkpath', '--stats', '--timeout=600', *ssh, '--', src, dest]

    def run_rsync(self, argv: list[str]) -> subprocess.CompletedProcess:
        try:
            return subprocess.run(argv, check=False, capture_output=True, text=True, errors='replace')
        except OSError as exc:
            return subprocess.CompletedProcess(argv, 127, '', f'rsync failed to start: {exc}')

    def pull_source(self, host: str, target: Target, source: str) -> tuple[dict[str, Any], subprocess.CompletedProcess]:
        proc = self.run_rsync(self.rsync_argv(host, target, source))
        if proc.returncode == 0:
            match = REG_COUNT.search(proc.stdout or '')
            return {'status': 'ok', 'files': int(match.group(1)) if match else 0}, proc
        stderr = proc.stderr or ''
        if proc.returncode == 23 and 'change_dir' in stderr and 'No such file or directory' in stderr:
            return {'status': 'absent'}, proc
        cause = first_error_line(stderr)
        return {'status': 'error', 'error': f'rsync exit {proc.returncode}: {cause}'}, proc

    def pull(self, host: str, target: Target) -> PullResult:
        attempt = self.start_attempt(host)
        results: dict[str, dict[str, Any]] = {}
        for index, source in enumerate(DIR_SOURCES):
            result, proc = self.pull_source(host, target, source)
            lines = [line.strip() for line in (proc.stderr or '').splitlines() if line.strip()]
            ssh_line = next((line for line in lines if line.startswith('ssh:')), '')
            # rsync exits 255 when ssh fails, but sometimes reads EOF first and exits 12 with the same ssh: line.
            if index == 0 and not target.is_local and (proc.returncode == 255 or (proc.returncode == 12 and ssh_line)):
                error = ssh_line or (lines[0] if lines else '')
                outcome = PullResult('unreachable', error=error or 'rsync exit 255')
                self.finish_attempt(attempt, outcome)
                return outcome
            results[source] = result
        errors = [r['error'] for r in results.values() if r['status'] == 'error']
        heartbeat_error = self.write_heartbeat(host, results)
        if heartbeat_error:
            errors.append(heartbeat_error)
        outcome = PullResult('failed' if errors else 'ok', results, '; '.join(errors) or None)
        self.finish_attempt(attempt, outcome)
        return outcome

    def write_heartbeat(self, host: str, sources: dict[str, dict[str, Any]]) -> str | None:
        """Write `_ship.json` atomically. Returns an error message, or None on success."""
        heartbeat = {
            'host': host,
            'shipped_at': datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'shipper_version': __version__,
            'sources': sources,
        }
        directory = self.inbox / host
        temp: str | None = None
        try:
            directory.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(dir=directory, prefix='_ship.', suffix='.tmp')
            with os.fdopen(fd, 'w') as f:
                f.write(json.dumps(heartbeat) + '\n')
            Path(temp).chmod(0o644)
            os.replace(temp, directory / '_ship.json')
        except OSError as exc:
            if temp is not None:
                Path(temp).unlink(missing_ok=True)
            return f'heartbeat not written: {exc}'
        return None

    def start_attempt(self, host: str) -> int | None:
        if self.conn is None:
            return None
        row = self.conn.execute(
            "insert into pull_attempts (host, started_at, status) values (%s, now(), 'running') returning id", (host,)
        ).fetchone()
        assert row is not None
        return row[0]

    def finish_attempt(self, attempt: int | None, outcome: PullResult) -> None:
        if self.conn is None or attempt is None:
            return
        error = outcome.error.replace('\x00', '�') if outcome.error else None
        self.conn.execute(
            'update pull_attempts set finished_at = now(), status = %s, error = %s where id = %s',
            (outcome.status, error, attempt),
        )
