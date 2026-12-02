"""Build a synthetic atuin `history.db` (real table DDL, WAL mode). `--newer` writes the second snapshot."""

import sqlite3
import sys
from pathlib import Path

DDL = """
CREATE TABLE history (
  id text primary key, timestamp integer not null, duration integer not null,
  exit integer not null, command text not null, cwd text not null,
  session text not null, hostname text not null, deleted_at integer,
  author text, intent text, shell text, author_kind integer,
  unique(timestamp, cwd, command))
"""

BASE_NS = 1_764_633_600_000_000_000  # 2025-12-02T00:00:00Z
HOST = 'boxA:alice'
Row = tuple[str, int, int, int, str, str, str, int | None]
# (id, timestamp ns, duration ns, exit, command, cwd, session, deleted_at ns)
ROWS: list[Row] = [
    ('c1', BASE_NS + 123_456_789, 1_500_000, 0, 'ls -la', '/tmp/a', 'sess1', None),
    ('c2', BASE_NS + 1_000_000_000, -1, 0, 'sleep 1', '/tmp/a', 'sess1', None),
    ('c3', BASE_NS + 2_000_000_000, 2_000_000_000, -1, 'make', '/tmp/b', 'sess1', None),
    ('c4', BASE_NS + 3_000_000_000, 5_000_000, 1, 'echo oops', '/tmp/b', 'sess2', BASE_NS + 3_600_000_123_000),
    ('c5', BASE_NS + 4_000_000_000, 7_000_000, 0, 'git status', '/tmp/c', 'sess2', None),
]
NEWER_NEW: Row = ('c6', BASE_NS + 5_000_000_000, 9_000_000, 0, 'pwd', '/tmp/c', 'sess3', None)
NEWER_DELETED = 'c5'
NEWER_MISSING = 'c2'


def rows_for(newer: bool) -> list[Row]:
    if not newer:
        return list(ROWS)
    out: list[Row] = []
    for r in ROWS:
        if r[0] == NEWER_MISSING:
            continue
        if r[0] == NEWER_DELETED:
            r = (*r[:7], BASE_NS + 7_200_000_000_000)
        out.append(r)
    out.append(NEWER_NEW)
    return out


def build(path: Path, newer: bool = False) -> None:
    conn = sqlite3.connect(path)
    try:
        conn.execute('pragma journal_mode=wal')
        conn.execute(DDL)
        conn.executemany(
            'insert into history (id, timestamp, duration, exit, command, cwd, session, hostname, deleted_at)'
            ' values (?, ?, ?, ?, ?, ?, ?, ?, ?)',
            [(r[0], r[1], r[2], r[3], r[4], r[5], r[6], HOST, r[7]) for r in rows_for(newer)],
        )
        conn.commit()
        conn.execute('pragma wal_checkpoint(truncate)')
    finally:
        conn.close()


if __name__ == '__main__':
    args = sys.argv[1:]
    build(Path(next(a for a in args if a != '--newer')), newer='--newer' in args)
