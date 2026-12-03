"""`bdongle episodes`: build episodes from records, list them, show one."""

import argparse
import sys
from datetime import date
from typing import Any, LiteralString, cast

import psycopg
from psycopg import sql

from brain_dongle import config, db, episodes
from brain_dongle.commands.show import INPUT_MAX, TEXT_MAX, _clock, _fmt, _label, _non_negative, clean, summarize
from brain_dongle.episodes import EpisodeRow

ASK_MAX = 120


def format_line(row: EpisodeRow, marker: str = '') -> str:
    """One list line; a non-empty `marker` goes between the counts (and ` corrected`) and the ask."""
    flag = ' corrected' if row.corrections else ''
    return (
        f'{row.id} {_fmt(row.started_at)} {clean(row.source)} {clean(row.host)} {clean(row.project) or "-"}'
        f' {row.turns}t {row.tool_calls}c{flag}{marker} {clean(row.ask_text, limit=ASK_MAX)}'
    )


def _build(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        result = episodes.build(conn, rebuild=args.rebuild)
    print(
        f'built {result.episodes} episodes from {result.sessions} sessions ({result.skipped_turns} user turns not asks)'
    )
    return 0


def _parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('must be YYYY-MM-DD') from exc


def _list(args: argparse.Namespace) -> int:
    cfg = config.load()
    cond, params = episodes.filter_sql(episodes.Filters(args.project, args.since, args.corrected))
    if args.session is not None:
        cond += ' and left(s.source_session_id, length(%s)) = %s'
        params = [*params, args.session, args.session]
    with db.connect(cfg.database_url) as conn:
        found = conn.execute(
            sql.SQL(
                'select e.id, e.started_at, s.source, s.host, e.project, e.turns, e.tool_calls, e.corrections,'
                ' e.ask_text from episodes e join sessions s on s.id = e.session_id where {}'
                ' order by e.started_at desc nulls last, e.id desc limit %s'
            ).format(sql.SQL(cast(LiteralString, cond))),
            [*params, args.limit],
        ).fetchall()
    for row in found:
        print(format_line(EpisodeRow(*row)))
    return 0


def print_episode(conn: psycopg.Connection, episode_id: int, *, full: bool = False) -> bool:
    """Print one episode as `episodes show` does; False when it does not exist."""
    head = conn.execute(
        'select e.id, e.session_id, e.seq, e.prev_episode_id, e.ask_text, e.final_text, e.first_seq, e.last_seq,'
        ' e.started_at, e.ended_at, e.project, s.source_session_id, s.source, s.host'
        ' from episodes e join sessions s on s.id = e.session_id where e.id = %s',
        (episode_id,),
    ).fetchone()
    if head is None:
        return False
    _transcript(conn, head, full)
    return True


def _show(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        if not print_episode(conn, args.id, full=args.full):
            print(f'bdongle episodes: no episode {args.id}', file=sys.stderr)
            return 1
    return 0


def _transcript(conn: psycopg.Connection, head: tuple[Any, ...], full: bool) -> None:
    ep_id, session_id, seq, prev_id, ask, final, first_seq, last_seq, started, ended, project, sid, source, host = head
    next_row = conn.execute(
        'select id from episodes where session_id = %s and seq = %s', (session_id, seq + 1)
    ).fetchone()
    print(f'episode {ep_id}  session {clean(sid)} {clean(source)} {clean(host)}')
    print(f'project {clean(project) or "-"}')
    print(f'time {_fmt(started)} → {_fmt(ended)}')
    print(f'prev {prev_id if prev_id is not None else "-"}  next {next_row[0] if next_row else "-"}')
    print()
    print(clean(ask, full=True))
    print()
    calls: dict[int, list[tuple[Any, ...]]] = {}
    for turn_id, name, call_input, output, outcome, denied_by in conn.execute(
        """
        select c.turn_id, c.name, c.input, c.output, c.outcome, c.denied_by
        from tool_calls c join turns t on t.id = c.turn_id
        where t.session_id = %s and t.seq between %s and %s order by c.id
        """,
        (session_id, first_seq, last_seq),
    ):
        calls.setdefault(turn_id, []).append((name, call_input, output, outcome, denied_by))
    for turn_id, role, ts, text, interrupted in conn.execute(
        'select id, role, ts, text, interrupted from turns'
        ' where session_id = %s and seq between %s and %s order by seq, id',
        (session_id, first_seq, last_seq),
    ).fetchall():
        flag = ' INTERRUPTED' if interrupted else ''
        print(f'[{_clock(ts)}] {clean(role)}: {clean(text, full=full, limit=TEXT_MAX)}{flag}')
        for name, call_input, output, outcome, denied_by in calls.get(turn_id, []):
            summary = clean(summarize(call_input), full=full, limit=INPUT_MAX)
            print(f'  → {clean(name)} {summary} [{_label(outcome, denied_by)}]')
            if full and output:
                for out_line in clean(output, full=True).splitlines():
                    print(f'    {out_line}')
    print()
    print('subagents:')
    for sub_sid, n_turns, n_fixes in conn.execute(
        """
        select s.source_session_id,
               (select count(*) from turns t where t.session_id = s.id),
               (select count(*) from corrections c where c.session_id = s.id)
        from episode_subagents x join sessions s on s.id = x.session_id
        where x.episode_id = %s order by s.started_at nulls first, s.id
        """,
        (ep_id,),
    ).fetchall():
        print(f'  {clean(sub_sid.rsplit("/", 1)[-1])} {n_turns} turns, {n_fixes} corrections')
    print('final:')
    print(clean(final, full=True) if final else '-')


def _help(parser: argparse.ArgumentParser) -> Any:
    def handler(args: argparse.Namespace) -> int:
        parser.print_help()
        return 2

    return handler


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('episodes', help='build, list and show episodes (each ask and what followed)')
    parser.set_defaults(handler=_help(parser))
    sub = parser.add_subparsers(dest='episodes_command', metavar='<subcommand>')
    build = sub.add_parser('build', help='build episodes for new or changed sessions')
    build.add_argument('--rebuild', action='store_true', help='rebuild every session')
    build.set_defaults(handler=_build)
    listing = sub.add_parser('list', help='list episodes, newest first')
    listing.add_argument('--session', help='source session id prefix')
    listing.add_argument('--project', help='case-insensitive substring of the project')
    listing.add_argument('--since', type=_parse_date, help='YYYY-MM-DD (UTC, inclusive)')
    listing.add_argument('--corrected', action='store_true', help='only episodes with corrections')
    listing.add_argument('--limit', type=_non_negative, default=20, help='episodes to list (default 20)')
    listing.set_defaults(handler=_list)
    show = sub.add_parser('show', help='print one episode with corrections flagged')
    show.add_argument('id', type=int)
    show.add_argument('--full', action='store_true', help='whole texts, plus tool outputs')
    show.set_defaults(handler=_show)
