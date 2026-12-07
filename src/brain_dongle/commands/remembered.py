"""`bdongle remembered`: list what agents saved with "remember this", newest first."""

import argparse
from typing import Any

from brain_dongle import config, db
from brain_dongle.commands.show import _non_negative, clean

DEFAULT_LIMIT = 20
TEXT_CHARS = 80


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        rows = conn.execute(
            'select id, at, tool, repo, scope_type, scope_value, text, filed_at, lesson_id, error'
            ' from remembered order by at desc, id desc limit %s',
            (args.limit,),
        ).fetchall()
    for rid, at, tool, repo, scope_type, scope_value, text, filed_at, lesson_id, error in rows:
        scope = 'model picks' if scope_type is None else scope_type + (f':{scope_value}' if scope_value else '')
        if lesson_id is not None:
            state = f'lesson #{lesson_id}'
        elif filed_at is not None:
            state = 'filed (lesson gone)'
        elif error:
            state = f'error: {clean(error)}'
        else:
            state = 'waiting'
        stamp = at.astimezone().strftime('%Y-%m-%d %H:%M')
        print(
            f'#{rid} {stamp} {clean(tool) or "-"} {clean(repo) or "-"} [{clean(scope)}]'
            f' {clean(text, limit=TEXT_CHARS)} → {state}'
        )
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('remembered', help='list what agents saved with "remember this", newest first')
    parser.add_argument('--limit', type=_non_negative, default=DEFAULT_LIMIT, help='how many (default 20)')
    parser.set_defaults(handler=run)
