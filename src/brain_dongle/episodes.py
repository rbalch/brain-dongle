"""Episodes: each real message Ryan typed, up to his next one, built from the records tables (M2)."""

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from typing import Any, LiteralString, NamedTuple

import psycopg

_REMINDER = re.compile(r'\A\s*<system-reminder>.*?</system-reminder>', re.DOTALL)
_NOT_ASKS = (
    '<task-notification>',
    '<local-command',
    '<bash-input>',
    '<bash-stdout>',
    '<bash-stderr>',
    'Caveat:',
    'This session is being continued',
    '[Request interrupted',
    '# AGENTS.md instructions',
    '<environment_context>',
    '<user_instructions>',
    '<user_shell_command>',
    '<recommended_plugins>',
    'Base directory for this skill',
)
_COMMAND_NAME = re.compile(r'<command-name>(.*?)</command-name>', re.DOTALL)
_COMMAND_ARGS = re.compile(r'<command-args>(.*?)</command-args>', re.DOTALL)
_HOME = re.compile(r'\A/(?:home|Users)/[^/]+')


@dataclass(frozen=True)
class BuildResult:
    sessions: int
    episodes: int
    skipped_turns: int


@dataclass(frozen=True)
class EpisodeRow:
    id: int
    started_at: datetime | None
    source: str
    host: str
    project: str | None
    turns: int
    tool_calls: int
    corrections: int
    ask_text: str


@dataclass(frozen=True)
class Filters:
    project: str | None
    since: date | None
    corrected: bool


def is_ask(text: str | None) -> str | None:
    """The ask text of a user turn, or None when the turn is not a message Ryan typed."""
    stripped = text or ''
    while (match := _REMINDER.match(stripped)) is not None:
        stripped = stripped[match.end() :]
    stripped = stripped.strip()
    if not stripped or stripped.startswith(_NOT_ASKS):
        return None
    name = _COMMAND_NAME.search(stripped)
    if name is not None:
        command = '/' + name.group(1).strip().lstrip('/')
        args = _COMMAND_ARGS.search(stripped)
        extra = args.group(1).strip() if args is not None else ''
        return f'{command} {extra}' if extra else command
    return stripped


def filter_sql(f: Filters) -> tuple[str, list[Any]]:
    """A SQL condition over alias `e` (episodes) and `s` (sessions), with its parameters."""
    parts: list[str] = []
    params: list[Any] = []
    if f.project is not None:
        parts.append("position(lower(%s) in lower(coalesce(e.project, ''))) > 0")
        params.append(f.project)
    if f.since is not None:
        parts.append('e.started_at >= %s')
        params.append(datetime.combine(f.since, time.min, tzinfo=UTC))
    if f.corrected:
        parts.append('e.corrections > 0')
    return (' and '.join(parts) if parts else 'true'), params


def _project(cwd: str | None) -> str | None:
    return None if cwd is None else _HOME.sub('~', cwd, count=1)


_FINGERPRINT = """
    select s.id, (select max(x.file_version_id) from sessions x where x.id = s.id or x.parent_session_id = s.id)::text
    from sessions s
    where s.parent_session_id is null and s.meta->>'parent_source_session_id' is null
    order by s.id
"""


def build(conn: psycopg.Connection, *, rebuild: bool = False) -> BuildResult:
    """Build episodes for top-level sessions that are new or changed (all of them with `rebuild`)."""
    done = dict(conn.execute('select session_id, fingerprint from episode_builds').fetchall())
    sessions = episodes = skipped = 0
    for session_id, fingerprint in conn.execute(_FINGERPRINT).fetchall():
        if not rebuild and done.get(session_id) == fingerprint:
            continue
        with conn.transaction():
            made, not_asks = _build_session(conn, session_id)
            conn.execute(
                'insert into episode_builds (session_id, fingerprint) values (%s, %s)'
                ' on conflict (session_id) do update set fingerprint = excluded.fingerprint, built_at = now()',
                (session_id, fingerprint),
            )
        sessions += 1
        episodes += made
        skipped += not_asks
    return BuildResult(sessions, episodes, skipped)


class _Turn(NamedTuple):
    id: int
    seq: int
    role: str
    ts: datetime | None
    text: str | None


class _Sub(NamedTuple):
    id: int
    started_at: datetime | None
    turns: int
    tool_calls: int
    corrections: int


class _Loaded(NamedTuple):
    project: str | None
    turns: list[_Turn]
    calls: dict[int, int]  # turn id -> tool calls
    last_call: dict[int, datetime | None]  # turn id -> latest call ts
    fixes: dict[int, int]  # turn id -> corrections
    subs: list[_Sub]


def _counts(conn: psycopg.Connection, sql: LiteralString, params: tuple[Any, ...]) -> dict[int, int]:
    return {key: n for key, n in conn.execute(sql, params).fetchall()}


def _load(conn: psycopg.Connection, session_id: int) -> _Loaded:
    cwd_row = conn.execute('select cwd from sessions where id = %s', (session_id,)).fetchone()
    turns = [
        _Turn(*row)
        for row in conn.execute(
            'select id, seq, role, ts, text from turns where session_id = %s order by seq, id', (session_id,)
        ).fetchall()
    ]
    calls: dict[int, int] = {}
    last_call: dict[int, datetime | None] = {}
    for turn_id, n, last in conn.execute(
        'select c.turn_id, count(*), max(c.ts) from tool_calls c join turns t on t.id = c.turn_id'
        ' where t.session_id = %s group by c.turn_id',
        (session_id,),
    ).fetchall():
        calls[turn_id] = n
        last_call[turn_id] = last
    fixes = _counts(
        conn, 'select turn_id, count(*) from corrections where session_id = %s group by turn_id', (session_id,)
    )
    children = conn.execute(
        'select id, started_at from sessions where parent_session_id = %s order by started_at nulls first, id',
        (session_id,),
    ).fetchall()
    ids = [row[0] for row in children]
    sub_turns = _counts(conn, 'select session_id, count(*) from turns where session_id = any(%s) group by 1', (ids,))
    sub_calls = _counts(
        conn,
        'select t.session_id, count(*) from tool_calls c join turns t on t.id = c.turn_id'
        ' where t.session_id = any(%s) group by 1',
        (ids,),
    )
    sub_fixes = _counts(
        conn, 'select session_id, count(*) from corrections where session_id = any(%s) group by 1', (ids,)
    )
    subs = [
        _Sub(sid, started, sub_turns.get(sid, 0), sub_calls.get(sid, 0), sub_fixes.get(sid, 0))
        for sid, started in children
    ]
    return _Loaded(_project(cwd_row[0] if cwd_row else None), turns, calls, last_call, fixes, subs)


def _attach_subagents(subs: list[_Sub], starts: list[datetime | None]) -> list[list[_Sub]]:
    """Per episode, the subagents whose start falls in its window; early or undated ones go to the first."""
    attached: list[list[_Sub]] = [[] for _ in starts]
    if not starts:
        return attached
    for sub in subs:
        target = 0
        if sub.started_at is not None:
            for k, start_ts in enumerate(starts):
                if start_ts is not None and start_ts <= sub.started_at:
                    target = k
        attached[target].append(sub)
    return attached


def _build_session(conn: psycopg.Connection, session_id: int) -> tuple[int, int]:
    """Rebuild one session's episodes inside the caller's transaction. Returns (episodes, user turns not asks)."""
    data = _load(conn, session_id)
    turns = data.turns
    asks: list[tuple[int, str]] = []  # (index into turns, ask text)
    not_asks = 0
    for i, turn in enumerate(turns):
        if turn.role != 'user':
            continue
        ask = is_ask(turn.text)
        if ask is None:
            not_asks += 1
        else:
            asks.append((i, ask))
    # Episode ranges: each ask runs to just before the next ask.
    bounds = [(start, asks[k + 1][0] if k + 1 < len(asks) else len(turns)) for k, (start, _) in enumerate(asks)]
    attached = _attach_subagents(data.subs, [turns[start].ts for start, _ in bounds])
    ids = _write(
        conn, session_id, data, [(turns[a:b], text) for (a, b), (_, text) in zip(bounds, asks, strict=True)], attached
    )
    return len(ids), not_asks


_FILL_SEARCH = """
    update episodes e set search =
        setweight(to_tsvector('english', left(e.ask_text, 50000)), 'A')
        || setweight(to_tsvector('english', left(coalesce(e.final_text, ''), 50000)), 'B')
        || setweight(to_tsvector('english', left(concat_ws(E'\\n',
            (select string_agg(t.text, E'\\n' order by t.session_id <> e.session_id, t.session_id, t.seq, t.id)
             from (select t.* from turns t
                   where t.session_id = e.session_id and t.seq between e.first_seq and e.last_seq
                   union all
                   select t.* from episode_subagents x join turns t on t.session_id = x.session_id
                   where x.episode_id = e.id) t),
            (select string_agg(concat_ws(E'\\n', c.name, c.input::text, c.output), E'\\n'
                               order by t.session_id <> e.session_id, t.session_id, t.seq, t.id, c.id)
             from (select t.* from turns t
                   where t.session_id = e.session_id and t.seq between e.first_seq and e.last_seq
                   union all
                   select t.* from episode_subagents x join turns t on t.session_id = x.session_id
                   where x.episode_id = e.id) t
             join tool_calls c on c.turn_id = t.id)
        ), 250000)), 'C')
    where e.id = %s
"""


def _write(
    conn: psycopg.Connection,
    session_id: int,
    data: _Loaded,
    ranges: list[tuple[list[_Turn], str]],
    attached: list[list[_Sub]],
) -> list[int]:
    """Upsert the episodes (ids stay stable by ask turn), replace subagent links, chain `prev_episode_id`."""
    keep = [rng[0].id for rng, _ in ranges]
    conn.execute('delete from episodes where session_id = %s and not (ask_turn_id = any(%s))', (session_id, keep))
    conn.execute(
        'delete from episode_subagents where session_id in (select id from sessions where parent_session_id = %s)',
        (session_id,),
    )
    ids: list[int] = []
    for k, (rng, ask) in enumerate(ranges):
        first = rng[0]
        subs = attached[k]
        final = next((t.text for t in reversed(rng) if t.role == 'assistant' and t.text), None)
        stamps = [t.ts for t in rng if t.ts is not None]
        stamps += [c for t in rng if (c := data.last_call.get(t.id)) is not None]
        row = conn.execute(
            """
            insert into episodes (session_id, ask_turn_id, seq, ask_text, final_text, first_seq, last_seq,
                                  started_at, ended_at, project, turns, tool_calls, corrections)
            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            on conflict (ask_turn_id) do update set
                session_id = excluded.session_id, seq = excluded.seq, ask_text = excluded.ask_text,
                final_text = excluded.final_text, first_seq = excluded.first_seq, last_seq = excluded.last_seq,
                started_at = excluded.started_at, ended_at = excluded.ended_at, project = excluded.project,
                turns = excluded.turns, tool_calls = excluded.tool_calls, corrections = excluded.corrections
            returning id
            """,
            (
                session_id,
                first.id,
                k + 1,
                ask,
                final,
                first.seq,
                rng[-1].seq,
                first.ts,
                max(stamps) if stamps else None,
                data.project,
                len(rng) + sum(s.turns for s in subs),
                sum(data.calls.get(t.id, 0) for t in rng) + sum(s.tool_calls for s in subs),
                sum(data.fixes.get(t.id, 0) for t in rng) + sum(s.corrections for s in subs),
            ),
        ).fetchone()
        assert row is not None
        ids.append(row[0])
        for sub in subs:
            conn.execute('insert into episode_subagents (session_id, episode_id) values (%s, %s)', (sub.id, row[0]))
    for episode_id in ids:
        conn.execute(_FILL_SEARCH, (episode_id,))
    for k, episode_id in enumerate(ids):
        conn.execute('update episodes set prev_episode_id = %s where id = %s', (ids[k - 1] if k else None, episode_id))
    return ids
