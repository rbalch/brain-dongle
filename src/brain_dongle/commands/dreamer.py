"""Read one local snapshot per frame. Never keep a connection while waiting for keys."""

import argparse
import curses
import os
import sys
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any

import psycopg
from psycopg.rows import dict_row

from brain_dongle import config, db, dream, dream_activity, dream_views, dreamer

_MIGRATE = 'Run bdongle db migrate'
_RUNS = """
    select id, started_at, finished_at, status, left(model,80) as model, left(prompt_version,48) as prompt_version,
           reflected, corrections, lessons_new, lessons_reinforced, lessons_narrowed, lessons_replaced, episodes_failed,
           status='failed' and error='interrupted' as interrupted, reported_at,
           case when octet_length(progress::text)<=16384 then progress end as progress
    from dream_runs
"""


def _read(conn: psycopg.Connection, view: str, model: str | None, plain: bool) -> dreamer.Frame:
    migrated = conn.execute(
        "select count(*) from schema_migrations where version in ('0038_dream_progress','0039_lesson_holds')"
    ).fetchone()
    if migrated != (2,):
        raise dreamer.Unavailable(_MIGRATE)
    if view == 'activity':
        return dream_activity.read(conn, plain=plain)
    now = datetime.now(UTC)
    with conn.cursor(row_factory=dict_row) as cur:
        if view == 'watch':
            latest = cur.execute(_RUNS + ' order by started_at desc, id desc limit 1').fetchone()
            return dream_views.watch(latest, now)
        history = cur.execute(
            _RUNS + " where finished_at is not null and status <> 'running' order by started_at desc, id desc limit 7"
        ).fetchall()
    metrics = None
    if model:
        metrics = (dream.ready_count(conn, model, now), *dream.repeat_rate(conn, model, now - timedelta(days=7)))
    return dream_views.morning(history, metrics)


def snapshot(view: str, *, plain: bool) -> dreamer.Frame:
    try:
        url, model = config.dreamer_settings()
    except (ValueError, OSError):
        raise dreamer.Unavailable('Cannot read config') from None
    try:
        with db.connect(url, connect_timeout=3) as conn, conn.transaction():
            conn.execute('set transaction isolation level repeatable read read only')
            conn.execute("set local statement_timeout = '3s'")
            return _read(conn, view, model, plain)
    except (psycopg.errors.UndefinedColumn, psycopg.errors.UndefinedTable):
        raise dreamer.Unavailable(_MIGRATE) from None
    except (psycopg.Error, ValueError, OverflowError, RecursionError, OSError):
        raise dreamer.Unavailable('Cannot read database') from None


def run(args: argparse.Namespace) -> int:
    try:
        if args.plain or not sys.stdout.isatty() or not sys.stdin.isatty() or os.getenv('TERM') in (None, 'dumb'):
            print(snapshot(args.view, plain=True).plain(args.view))
        else:
            curses.wrapper(dreamer.Viewer(partial(snapshot, plain=False), args.view).run)
    except dreamer.Unavailable as exc:
        print(f'bdongle dreamer: {exc}', file=sys.stderr)
        return 1
    except curses.error:
        print('bdongle dreamer: Cannot open terminal. Try --plain.', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('dreamer', help='watch dream progress, lesson changes and finished runs')
    parser.add_argument('view', choices=dreamer.VIEWS, nargs='?', default='watch')
    parser.add_argument('--plain', action='store_true', help='print one snapshot without private evidence')
    parser.set_defaults(handler=run)
