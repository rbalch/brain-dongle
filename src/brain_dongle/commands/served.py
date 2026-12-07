"""`bdongle served`: list the lessons handed to sessions, newest first."""

import argparse
from typing import Any

from brain_dongle import config, db
from brain_dongle.commands.show import _non_negative, clean

DEFAULT_LIMIT = 20


def _like_escape(text: str) -> str:
    return text.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    cond, params = 'true', []
    if args.session:
        cond = "s.source_session_id like %s escape '\\'"
        params.append(_like_escape(args.session) + '%')
    params.append(args.limit)
    with db.connect(cfg.database_url) as conn:
        rows = conn.execute(
            'select s.id, s.at, s.tool, s.via, s.host, s.repo, s.cwd, s.source_session_id,'
            ' coalesce(array_agg(l.lesson_id order by l.position) filter (where l.lesson_id is not null), %s::bigint[])'
            ' from serves s left join serve_lessons l on l.serve_id = s.id'
            f' where {cond} group by s.id order by s.at desc, s.id desc limit %s',
            [[], *params],
        ).fetchall()
    for serve_id, at, tool, via, host, repo, cwd, session, lessons in rows:
        stamp = at.astimezone().strftime('%Y-%m-%d %H:%M')
        shown = ' '.join(f'#{i}' for i in lessons) or 'none'
        print(
            f'#{serve_id} {stamp} {clean(tool)}/{clean(via)} {clean(host) or "-"} {clean(repo or cwd)}'
            f' session {clean(session[:8]) if session else "-"} → {shown}'
        )
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('served', help='list the lessons handed to sessions, newest first')
    parser.add_argument('--limit', type=_non_negative, default=DEFAULT_LIMIT, help='how many serves (default 20)')
    parser.add_argument('--session', help='only serves whose session id starts with this')
    parser.set_defaults(handler=run)
