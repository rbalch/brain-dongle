"""Ship tool files to the inbox. Read-only on the tool side: nothing here opens a tool file for writing."""

import json
import os
import shlex
import socket
import sqlite3
import subprocess
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brain_dongle import __version__

DIR_SOURCES = ('claude', 'codex', 'pi')
SOURCE_NAMES = (*DIR_SOURCES, 'atuin')


def default_sources() -> dict[str, Path]:
    home = Path.home()
    return {
        'claude': home / '.claude' / 'projects',
        'codex': home / '.codex' / 'sessions',
        'pi': home / '.pi' / 'agent' / 'sessions',
        'atuin': home / '.atuin' / 'data' / 'history.db',
    }


def default_state_dir() -> Path:
    base = os.environ.get('XDG_STATE_HOME')
    return (Path(base) if base else Path.home() / '.local' / 'state') / 'bdongle'


def default_host() -> str:
    return socket.gethostname().split('.')[0]


def rsync_cmd(src: str, dest: str) -> list[str]:
    return ['rsync', '-rt', '--mkpath', '--', src, dest]


@dataclass
class Shipper:
    dest: str
    host: str
    sources: dict[str, Path]
    state_dir: Path
    dry_run: bool = False

    def target(self, *parts: str) -> str:
        return '/'.join([self.dest.rstrip('/'), self.host, *parts])

    def run_rsync(self, src: str, dest: str) -> dict[str, Any] | None:
        """Run rsync; return an error entry (with rsync's last stderr line), or None on success."""
        try:
            proc = subprocess.run(rsync_cmd(src, dest), check=False, capture_output=True, text=True)
        except OSError as exc:
            return {'status': 'error', 'error': f'rsync failed to start: {exc}'}
        if proc.returncode != 0:
            if proc.stderr:
                print(proc.stderr.rstrip(), file=sys.stderr)
            lines = [line.strip() for line in proc.stderr.splitlines() if line.strip()]
            cause = next((line for line in lines if not line.startswith('rsync error:')), lines[-1] if lines else '')
            why = f': {cause}' if cause else ''
            return {'status': 'error', 'error': f'rsync exit {proc.returncode}{why}'}
        return None

    def ship_dir(self, name: str, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {'status': 'absent'}
        if not path.is_dir():
            return {'status': 'error', 'error': 'not a directory'}
        src, dest = f'{path}/', self.target(name) + '/'
        if self.dry_run:
            print(shlex.join(rsync_cmd(src, dest)))
        elif (err := self.run_rsync(src, dest)) is not None:
            return err
        return {'status': 'ok', 'files': count_files(path)}

    def ship_atuin(self, path: Path) -> dict[str, Any]:
        if not path.exists():
            return {'status': 'absent'}
        if not path.is_file():
            return {'status': 'error', 'error': 'not a file'}
        snapshot = self.state_dir / 'atuin' / 'history.db'
        dest = self.target('atuin', 'history.db')
        if self.dry_run:
            print(shlex.join(rsync_cmd(str(snapshot), dest)))
            return {'status': 'ok', 'files': 1}
        try:
            snapshot_atuin(path, snapshot)
        except (sqlite3.Error, OSError) as exc:
            return {'status': 'error', 'error': f'snapshot failed: {exc}'}
        if (err := self.run_rsync(str(snapshot), dest)) is not None:
            return err
        return {'status': 'ok', 'files': 1}

    def ship(self) -> tuple[dict[str, Any], int]:
        results: dict[str, Any] = {}
        for name in DIR_SOURCES:
            results[name] = self.ship_dir(name, self.sources[name])
        results['atuin'] = self.ship_atuin(self.sources['atuin'])
        heartbeat = {
            'host': self.host,
            'shipped_at': datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ'),
            'shipper_version': __version__,
            'sources': results,
        }
        beat_ok = self.ship_heartbeat(heartbeat)
        failed = any(r['status'] == 'error' for r in results.values()) or not beat_ok
        return heartbeat, 1 if failed else 0

    def ship_heartbeat(self, heartbeat: dict[str, Any]) -> bool:
        """Write and ship the heartbeat. False, with a message on stderr, when it did not land."""
        dest = self.target('_ship.json')
        local = self.state_dir / '_ship.json'
        if self.dry_run:
            print(shlex.join(rsync_cmd(str(local), dest)))
            print(json.dumps(heartbeat, indent=2))
            return True
        try:
            self.state_dir.mkdir(parents=True, exist_ok=True)
            local.write_text(json.dumps(heartbeat) + '\n')
        except OSError as exc:
            print(f'heartbeat not written: {exc}', file=sys.stderr)
            return False
        if (err := self.run_rsync(str(local), dest)) is not None:
            print(f'heartbeat not shipped: {err["error"]}', file=sys.stderr)
            return False
        return True


def count_files(path: Path) -> int:
    """Regular files only: `rsync -rt` skips symlinks."""
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            f = Path(root) / name
            if f.is_file() and not f.is_symlink():
                total += 1
    return total


def snapshot_atuin(src: Path, snapshot: Path) -> None:
    """Back up a possibly WAL-mode DB through a read-only connection. Never falls back to a writable one."""
    if snapshot.resolve() == src.resolve() or (snapshot.exists() and os.path.samefile(snapshot, src)):
        raise OSError('snapshot path is the source file; choose another --state-dir')
    snapshot.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ('', '-wal', '-shm', '-journal'):
        snapshot.with_name(snapshot.name + suffix).unlink(missing_ok=True)
    # as_uri() percent-encodes `?`, `#` and `%`, so the path cannot swallow the `mode=ro` query.
    uri = src.resolve().as_uri() + '?mode=ro'
    with closing(sqlite3.connect(uri, uri=True)) as source, closing(sqlite3.connect(snapshot)) as target:
        source.backup(target)
    # Both connections are closed here, so the copy's WAL (if any) is folded into one file.
