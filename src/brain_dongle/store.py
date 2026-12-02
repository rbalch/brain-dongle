"""Write parsed records to Postgres. Idempotent: every table upserts on its unique key.

`upsert` runs inside the caller's transaction, so a file's records land together or not at all.
"""

from collections.abc import Iterable
from dataclasses import fields, replace
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from brain_dongle.records import ParseContext, Record, Session, ShellCommand, ToolCall, Turn

_ORDER: tuple[type, ...] = (Session, Turn, ToolCall, ShellCommand)


class MissingParentError(Exception):
    """A turn's session, or a call's turn, is in neither this file nor the database."""


def _clean(value: Any) -> Any:
    """Replace NUL (which Postgres text and jsonb reject) with U+FFFD in strings, at any depth."""
    if isinstance(value, str):
        return value.replace('\x00', '\ufffd')
    if isinstance(value, list):
        return [_clean(v) for v in value]
    if isinstance(value, dict):
        return {_clean(k): _clean(v) for k, v in value.items()}
    return value


def _scrub(rec: Record) -> Record:
    return replace(rec, **{f.name: _clean(getattr(rec, f.name)) for f in fields(rec)})


def _json(value: object) -> Jsonb | None:
    return None if value is None else Jsonb(value)


def _lookup(conn: psycopg.Connection, table: str, source: str, column: str, value: str) -> int:
    if table == 'sessions':
        row = conn.execute('select id from sessions where source = %s and source_session_id = %s', (source, value))
    else:
        row = conn.execute('select id from turns where source = %s and source_turn_id = %s', (source, value))
    found = row.fetchone()
    if found is None:
        raise MissingParentError(f'{table[:-1]} {value!r} ({column}) is not in the database')
    return found[0]


def _session(conn: psycopg.Connection, ctx: ParseContext, rec: Session) -> None:
    meta = dict(rec.meta or {})
    if rec.parent_source_session_id is not None:
        meta['parent_source_session_id'] = rec.parent_source_session_id
    conn.execute(
        """
        insert into sessions (source, source_session_id, host, cwd, git_branch, model, title,
                              started_at, ended_at, file_version_id, meta)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (source, source_session_id) do update set
            host = excluded.host, cwd = excluded.cwd, git_branch = excluded.git_branch,
            model = excluded.model, title = excluded.title, started_at = excluded.started_at,
            ended_at = excluded.ended_at, file_version_id = excluded.file_version_id, meta = excluded.meta
        """,
        (
            ctx.source,
            rec.source_session_id,
            ctx.host,
            rec.cwd,
            rec.git_branch,
            rec.model,
            rec.title,
            rec.started_at,
            rec.ended_at,
            ctx.file_version_id,
            _json(meta or None),
        ),
    )


def _turn(conn: psycopg.Connection, ctx: ParseContext, rec: Turn) -> None:
    session_id = _lookup(conn, 'sessions', ctx.source, 'source_session_id', rec.source_session_id)
    conn.execute(
        """
        insert into turns (session_id, source, source_turn_id, parent_source_turn_id, seq, role, ts, text,
                           interrupted, model, file_version_id, line, raw)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (source, source_turn_id) do update set
            session_id = excluded.session_id, parent_source_turn_id = excluded.parent_source_turn_id,
            seq = excluded.seq, role = excluded.role, ts = excluded.ts, text = excluded.text,
            interrupted = excluded.interrupted, model = excluded.model,
            file_version_id = excluded.file_version_id, line = excluded.line, raw = excluded.raw
        """,
        (
            session_id,
            ctx.source,
            rec.source_turn_id,
            rec.parent_source_turn_id,
            rec.seq,
            rec.role,
            rec.ts,
            rec.text,
            rec.interrupted,
            rec.model,
            ctx.file_version_id,
            rec.line,
            _json(rec.raw),
        ),
    )


def _call(conn: psycopg.Connection, ctx: ParseContext, rec: ToolCall) -> None:
    turn_id = _lookup(conn, 'turns', ctx.source, 'source_turn_id', rec.source_turn_id)
    conn.execute(
        """
        insert into tool_calls (turn_id, source, source_call_id, name, input, output, is_error, outcome,
                                denied_by, ts, file_version_id, line)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (source, source_call_id) do update set
            turn_id = excluded.turn_id, name = excluded.name, input = excluded.input,
            output = excluded.output, is_error = excluded.is_error, outcome = excluded.outcome,
            denied_by = excluded.denied_by, ts = excluded.ts,
            file_version_id = excluded.file_version_id, line = excluded.line
        """,
        (
            turn_id,
            ctx.source,
            rec.source_call_id,
            rec.name,
            _json(rec.input),
            rec.output,
            rec.is_error,
            rec.outcome,
            rec.denied_by,
            rec.ts,
            ctx.file_version_id,
            rec.line,
        ),
    )


def _command(conn: psycopg.Connection, ctx: ParseContext, rec: ShellCommand) -> None:
    conn.execute(
        """
        insert into shell_commands (host, source_command_id, ts, duration_ms, exit_code, command, cwd,
                                    shell_session, hostname, deleted_at, file_version_id)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (host, source_command_id) do update set
            ts = excluded.ts, duration_ms = excluded.duration_ms, exit_code = excluded.exit_code,
            command = excluded.command, cwd = excluded.cwd, shell_session = excluded.shell_session,
            hostname = excluded.hostname, deleted_at = excluded.deleted_at,
            file_version_id = excluded.file_version_id
        """,
        (
            ctx.host,
            rec.source_command_id,
            rec.ts,
            rec.duration_ms,
            rec.exit_code,
            rec.command,
            rec.cwd,
            rec.shell_session,
            rec.hostname,
            rec.deleted_at,
            ctx.file_version_id,
        ),
    )


def upsert(conn: psycopg.Connection, ctx: ParseContext, records: Iterable[Record]) -> None:
    """Write records in dependency order (sessions, turns, calls, commands), then link subagent parents."""
    ordered = sorted((_scrub(r) for r in records), key=lambda r: _ORDER.index(type(r)))
    for rec in ordered:
        match rec:
            case Session():
                _session(conn, ctx, rec)
            case Turn():
                _turn(conn, ctx, rec)
            case ToolCall():
                _call(conn, ctx, rec)
            case ShellCommand():
                _command(conn, ctx, rec)
    conn.execute(
        """
        update sessions c set parent_session_id = p.id
        from sessions p
        where p.source = c.source
          and p.source_session_id = c.meta->>'parent_source_session_id'
          and c.parent_session_id is distinct from p.id
        """
    )
