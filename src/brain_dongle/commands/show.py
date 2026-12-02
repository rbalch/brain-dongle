"""`bdongle show`: list the newest sessions, or print one as a plain-text transcript with corrections flagged."""

import argparse
import json
import re
from datetime import UTC, datetime
from typing import Any

import psycopg

from brain_dongle import config, db

TEXT_MAX = 300
INPUT_MAX = 120
SUMMARY_KEYS = ('command', 'file_path', 'path', 'pattern', 'query', 'url')

# OSC (ESC ] ... BEL or ST), CSI (ESC [ ... final), then any other two-byte escape.
_ANSI = re.compile(r'\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)?|\x1b\[[0-?]*[ -/]*[@-~]?|\x1b[@-_]?')
_CONTROL = re.compile('[\x00-\x1f\x7f-\x9f]')
_CONTROL_KEEP_WS = re.compile('[\x00-\x08\x0b-\x1f\x7f-\x9f]')


def clean(value: object, *, full: bool = False, limit: int | None = None) -> str:
    """Make collected content safe to print: newlines, then escapes and control characters, then truncate."""
    text = '' if value is None else str(value)
    if not full:
        text = text.replace('\r\n', '\n').replace('\n', '⏎')
    text = _ANSI.sub('', text)
    text = (_CONTROL_KEEP_WS if full else _CONTROL).sub('', text)
    return text if full or limit is None else text[:limit]


def _fmt(ts: datetime | None) -> str:
    return '-' if ts is None else ts.astimezone(UTC).strftime('%Y-%m-%d %H:%M')


def _clock(ts: datetime | None) -> str:
    return '--:--:--' if ts is None else ts.astimezone(UTC).strftime('%H:%M:%S')


def summarize(value: Any) -> str:
    """The first present summary key's value, else compact JSON."""
    if isinstance(value, dict):
        for key in SUMMARY_KEYS:
            if key in value:
                found = value[key]
                return found if isinstance(found, str) else json.dumps(found, separators=(',', ':'), ensure_ascii=False)
    return '' if value is None else json.dumps(value, separators=(',', ':'), ensure_ascii=False)


def _label(outcome: str, denied_by: str | None) -> str:
    if outcome == 'denied':
        return f'DENIED({denied_by})' if denied_by else 'DENIED'
    return 'INTERRUPTED' if outcome == 'interrupted' else outcome


def _filters(args: argparse.Namespace) -> list[Any]:
    return [args.source, args.source, args.host, args.host]


_FILTER_SQL = '(%s::text is null or s.source = %s) and (%s::text is null or s.host = %s)'


def _list(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    rows = conn.execute(
        """
        select s.source_session_id, s.source, s.host, s.started_at, s.title, s.cwd,
               (select count(*) from turns t where t.session_id = s.id),
               (select count(*) from corrections c where c.session_id = s.id)
        from sessions s
        where """
        + _FILTER_SQL
        + """
        order by s.started_at desc nulls last, s.id desc
        limit %s
        """,
        [*_filters(args), args.limit],
    ).fetchall()
    for sid, source, host, started, title, cwd, turns, corrections in rows:
        label = clean(title or cwd, limit=TEXT_MAX)
        line = (
            f'{clean(sid[:8])} {clean(source)} {clean(host)} {_fmt(started)} {turns} turns, {corrections} corrections'
        )
        print(f'{line} {label}'.rstrip())
    return 0


def _transcript(conn: psycopg.Connection, row: tuple[Any, ...], full: bool) -> None:
    sid, source, host, cwd, branch, model, started, ended, parent, meta_parent, row_id = row
    print(f'session: {clean(sid)}')
    print(f'source: {clean(source)}  host: {clean(host)}')
    print(f'cwd: {clean(cwd, full=full, limit=TEXT_MAX) or "-"}')
    print(f'branch: {clean(branch) or "-"}  model: {clean(model) or "-"}')
    print(f'started: {_fmt(started)}  ended: {_fmt(ended)}')
    shown_parent = parent or meta_parent
    if shown_parent:
        print(f'parent: {clean(shown_parent)}')
    print()
    calls: dict[int, list[tuple[Any, ...]]] = {}
    for turn_id, name, call_input, output, outcome, denied_by in conn.execute(
        """
        select c.turn_id, c.name, c.input, c.output, c.outcome, c.denied_by
        from tool_calls c join turns t on t.id = c.turn_id
        where t.session_id = %s order by c.id
        """,
        (row_id,),
    ):
        calls.setdefault(turn_id, []).append((name, call_input, output, outcome, denied_by))
    for turn_id, role, ts, text, interrupted in conn.execute(
        'select id, role, ts, text, interrupted from turns where session_id = %s order by seq, id', (row_id,)
    ).fetchall():
        flag = ' INTERRUPTED' if interrupted else ''
        print(f'[{_clock(ts)}] {clean(role)}: {clean(text, full=full, limit=TEXT_MAX)}{flag}')
        for name, call_input, output, outcome, denied_by in calls.get(turn_id, []):
            summary = clean(summarize(call_input), full=full, limit=INPUT_MAX)
            print(f'  → {clean(name)} {summary} [{_label(outcome, denied_by)}]')
            if full and output:
                for out_line in clean(output, full=True).splitlines():
                    print(f'    {out_line}')


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        if args.prefix is None:
            return _list(conn, args)
        rows = conn.execute(
            """
            select s.source_session_id, s.source, s.host, s.cwd, s.git_branch, s.model, s.started_at, s.ended_at,
                   p.source_session_id, s.meta->>'parent_source_session_id', s.id
            from sessions s
            left join sessions p on p.id = s.parent_session_id
            where left(s.source_session_id, length(%s)) = %s and """
            + _FILTER_SQL
            + """
            order by s.started_at desc nulls last, s.id desc
            """,
            [args.prefix, args.prefix, *_filters(args)],
        ).fetchall()
        if not rows:
            print(f'no session matches {clean(args.prefix)!r}')
            return 1
        if len(rows) > 1:
            print(f'{len(rows)} sessions match {clean(args.prefix)!r}; give a longer prefix:')
            for r in rows:
                print(f'  {clean(r[0])} {clean(r[1])} {clean(r[2])} {_fmt(r[6])}')
            return 2
        _transcript(conn, rows[0], args.full)
    return 0


def _non_negative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('must be 0 or more')
    return number


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('show', help='list sessions, or print one with corrections flagged')
    parser.add_argument('prefix', nargs='?', help='session id prefix; omit to list the newest sessions')
    parser.add_argument('--source')
    parser.add_argument('--host')
    parser.add_argument('--limit', type=_non_negative, default=20, help='sessions to list (default 20)')
    parser.add_argument('--full', action='store_true', help='whole texts, plus tool outputs')
    parser.set_defaults(handler=run)
