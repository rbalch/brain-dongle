"""Seeding helpers for the episode tests: synthetic sessions inserted straight into the records tables."""

import itertools
import json
from datetime import UTC, datetime, timedelta

import psycopg

NOTIFICATION = '<task-notification>done</task-notification>'
REMINDER = '<system-reminder>\nremember this\n</system-reminder>'
COMMAND = '<command-message>planner</command-message>\n<command-name>/planner</command-name>\n'
BASE = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)
_ids = itertools.count(1)


def at(minutes: int) -> datetime:
    return BASE + timedelta(minutes=minutes)


def new_version(db: psycopg.Connection, tag: str) -> int:
    sha = f'sha-{next(_ids)}'
    db.execute('insert into raw_files (sha256, size, archive_path) values (%s, 1, %s)', (sha, f'/tmp/{sha}'))
    row = db.execute(
        "insert into file_versions (host, source, rel_path, sha256) values ('hostA', 'claude', %s, %s) returning id",
        (f'{tag}-{sha}', sha),
    ).fetchone()
    assert row is not None
    return row[0]


def mk_session(
    db: psycopg.Connection,
    sid: str,
    *,
    cwd: str | None = '/home/ryan/code/x',
    started: datetime | None = BASE,
    parent: int | None = None,
    meta: dict | None = None,
    host: str = 'hostA',
    source: str = 'claude',
) -> int:
    fv = new_version(db, sid)
    row = db.execute(
        'insert into sessions (source, source_session_id, host, cwd, started_at, parent_session_id, meta,'
        ' file_version_id) values (%s, %s, %s, %s, %s, %s, %s::jsonb, %s) returning id',
        (source, sid, host, cwd, started, parent, json.dumps(meta) if meta else None, fv),
    ).fetchone()
    assert row is not None
    return row[0]


def mk_turn(
    db: psycopg.Connection,
    session: int,
    seq: int,
    role: str,
    text: str | None,
    *,
    interrupted: bool = False,
) -> int:
    fv = db.execute('select file_version_id from sessions where id = %s', (session,)).fetchone()
    assert fv is not None
    row = db.execute(
        'insert into turns (session_id, source, source_turn_id, seq, role, ts, text, interrupted, file_version_id)'
        " values (%s, 'claude', %s, %s, %s, %s, %s, %s, %s) returning id",
        (session, f'turn-{next(_ids)}', seq, role, at(seq), text, interrupted, fv[0]),
    ).fetchone()
    assert row is not None
    return row[0]


def mk_call(
    db: psycopg.Connection,
    turn: int,
    outcome: str = 'ok',
    minute: int | None = None,
    *,
    name: str = 'Bash',
    call_input: dict | None = None,
    output: str | None = None,
) -> None:
    fv = db.execute(
        'select s.file_version_id from turns t join sessions s on s.id = t.session_id where t.id = %s', (turn,)
    ).fetchone()
    assert fv is not None
    db.execute(
        'insert into tool_calls (turn_id, source, source_call_id, name, input, output, outcome, ts, file_version_id)'
        " values (%s, 'claude', %s, %s, %s::jsonb, %s, %s, %s, %s)",
        (
            turn,
            f'call-{next(_ids)}',
            name,
            None if call_input is None else json.dumps(call_input),
            output,
            outcome,
            None if minute is None else at(minute),
            fv[0],
        ),
    )


def turn_id(db: psycopg.Connection, session: int, seq: int) -> int:
    row = db.execute('select id from turns where session_id = %s and seq = %s', (session, seq)).fetchone()
    assert row is not None
    return row[0]


def bump(db: psycopg.Connection, session: int) -> None:
    """A new file version for the session: the session row and its turns are re-pointed at it."""
    fv = new_version(db, 'bump')
    db.execute('update sessions set file_version_id = %s where id = %s', (fv, session))
    db.execute('update turns set file_version_id = %s where session_id = %s', (fv, session))


def abc_session(db: psycopg.Connection, sid: str = 'sess-abc', **kw) -> int:
    """[ask A, reply, notification, reply, ask B, reply] at seq 0..5, minutes 0..5."""
    s = mk_session(db, sid, **kw)
    mk_turn(db, s, 0, 'user', 'ask A')
    mk_turn(db, s, 1, 'assistant', 'reply one')
    mk_turn(db, s, 2, 'user', NOTIFICATION)
    mk_turn(db, s, 3, 'assistant', 'reply two')
    mk_turn(db, s, 4, 'user', 'ask B')
    mk_turn(db, s, 5, 'assistant', 'reply three')
    return s


def corrections_case(db: psycopg.Connection) -> int:
    s = abc_session(db)
    mk_call(db, turn_id(db, s, 1), outcome='denied')
    sub = mk_session(db, 'sess-abc/agent-1', parent=s, started=at(4))
    mk_turn(db, sub, 0, 'user', 'sub ask')
    mk_turn(db, sub, 1, 'assistant', 'stopped', interrupted=True)
    return s
