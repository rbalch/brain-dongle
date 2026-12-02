"""Parser for the `atuin` source: a shipped `history.db` snapshot becomes `ShellCommand` records."""

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote

from brain_dongle.records import ParseContext, ShellCommand

EPOCH_UTC = datetime(1970, 1, 1, tzinfo=UTC)

QUERY = 'select id, timestamp, duration, exit, command, cwd, session, hostname, deleted_at from history order by rowid'


def accepts(rel_path: str) -> bool:
    return rel_path == 'history.db'


def _ts(ns: int) -> datetime:
    """Nanoseconds since the epoch to an aware datetime, exact to the microsecond."""
    return EPOCH_UTC + timedelta(microseconds=ns // 1000)


def parse(path: Path, ctx: ParseContext) -> Iterator[ShellCommand]:
    # Archive files never change, and the snapshot has no -wal/-shm, so `immutable=1` keeps
    # SQLite from trying to create them in a read-only archive directory.
    conn = sqlite3.connect(f'file:{quote(str(path))}?mode=ro&immutable=1', uri=True)
    try:
        for id_, ts, duration, exit_, command, cwd, session, hostname, deleted_at in conn.execute(QUERY):
            yield ShellCommand(
                source_command_id=id_,
                ts=_ts(ts),
                command=command,
                duration_ms=None if duration < 0 else duration // 1_000_000,
                exit_code=None if exit_ < 0 else exit_,
                cwd=cwd,
                shell_session=session,
                hostname=hostname,
                deleted_at=None if deleted_at is None else _ts(deleted_at),
            )
    finally:
        conn.close()
