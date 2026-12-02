"""`bdongle alert`: one Slack line per ingest failure or silent host; silence when all is well."""

import argparse
import os
import sys
from datetime import UTC, datetime
from typing import Any

import psycopg

from brain_dongle import alert, config, db


def _now(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f'not an ISO timestamp: {value!r}') from None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    now: datetime = args.now or datetime.now(UTC)
    failure: str | None = None
    try:
        with db.connect(cfg.database_url) as conn:
            found = alert.collect(
                conn,
                cfg,
                now,
                os.environ.get('SERVICE_RESULT') or os.environ.get('MONITOR_SERVICE_RESULT'),
                os.environ.get('EXIT_STATUS') or os.environ.get('MONITOR_EXIT_STATUS'),
            )
            for a in found:
                print(a.message)
            if args.dry_run or not found:
                return 0
            try:
                alert.post(cfg, [a.message for a in found])
            except alert.DeliveryError as exc:
                failure = str(exc)
            with conn.transaction():
                for a in found:
                    conn.execute(
                        'insert into alerts (sent_at, kind, host, message, delivered) values (%s, %s, %s, %s, %s)',
                        (now, a.kind, a.host, a.message, failure is None),
                    )
    except psycopg.Error as exc:
        print(f'bdongle alert: database error ({type(exc).__name__})', file=sys.stderr)
        return 1
    if failure is not None:
        print(f'bdongle alert: not delivered: {failure}', file=sys.stderr)
        return 1
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('alert', help='send a Slack line per ingest failure or silent host')
    parser.add_argument('--dry-run', action='store_true', help='print the lines; no POST, no rows')
    parser.add_argument('--now', type=_now, default=None, help='ISO time to check against (default: now, UTC)')
    parser.set_defaults(handler=run)
