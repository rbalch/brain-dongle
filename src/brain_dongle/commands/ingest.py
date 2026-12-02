"""`bdongle ingest`: land the inbox, parse what landed, record the run."""

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from brain_dongle import config, db, land, parse

log = logging.getLogger(__name__)

LOCK_NAME = 'bdongle ingest'  # the lock is per schema: one ingest at a time per set of tables
LOCK_KEY_SQL = 'hashtextextended(%s || current_schema(), 0)'


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    inbox: Path = args.inbox or cfg.inbox
    archive: Path = args.archive or cfg.archive
    with db.connect(cfg.database_url) as conn:
        lock = conn.execute('select pg_try_advisory_lock(' + LOCK_KEY_SQL + ')', (LOCK_NAME,)).fetchone()
        if lock is None or not lock[0]:
            print('another ingest is running', file=sys.stderr)
            return 1
        row = conn.execute("insert into ingest_runs (status) values ('running') returning id").fetchone()
        assert row is not None
        run_id = row[0]
        landed = land.LandResult()
        try:
            land.land(conn, inbox, archive, landed)
            if args.reparse:
                parse.reset(conn, args.source)
            parsed = parse.parse_pending(conn, archive)
            errors = len(landed.errors) + parsed.parse_errors
            status = 'failed' if landed.land_errors else 'ok'
            text = '\n'.join([*landed.land_errors, *landed.errors]).replace('\x00', '\ufffd') or None
            conn.execute(
                """
                update ingest_runs set status = %s, finished_at = now(), files_landed = %s,
                    files_parsed = %s, parse_errors = %s, error = %s
                where id = %s
                """,
                (status, landed.files_landed, parsed.files_parsed, errors, text, run_id),
            )
        except Exception as exc:
            log.exception('ingest run %s failed', run_id)
            message = f'{type(exc).__name__}: {exc}'
            conn.execute(
                "update ingest_runs set status = 'failed', finished_at = now(), files_landed = %s, error = %s "
                'where id = %s',
                (landed.files_landed, message.replace('\x00', '\ufffd'), run_id),
            )
            print(f'ingest run {run_id} failed: {message}', file=sys.stderr)
            return 1
    if status == 'failed':
        print(f'ingest run {run_id} failed: {len(landed.land_errors)} landing errors', file=sys.stderr)
        return 1
    print(
        f'ingest run {run_id} ok: landed {landed.files_landed} files, parsed {parsed.files_parsed}, '
        f'{errors} parse errors'
    )
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('ingest', help='land the inbox into the archive and parse it')
    parser.add_argument('--inbox', type=Path, help='inbox directory (default: config)')
    parser.add_argument('--archive', type=Path, help='archive directory (default: config)')
    parser.add_argument('--reparse', action='store_true', help='delete records and rebuild them from the archive')
    parser.add_argument('--source', help='with --reparse: only this source')

    def handler(args: argparse.Namespace) -> int:
        if args.source and not args.reparse:
            parser.error('--source requires --reparse')
        return run(args)

    parser.set_defaults(handler=handler)
