"""`bdongle recap`: post what the last dreams changed in the lessons, only when something changed."""

import argparse
import sys
from datetime import UTC, datetime
from typing import Any

from brain_dongle import alert, config, db, recap


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.llm_model is None:
        print('bdongle recap: llm_model is not configured', file=sys.stderr)
        return 1
    with db.connect(cfg.database_url) as conn, conn.transaction():
        if not args.dry_run:
            lock = conn.execute(
                "select pg_try_advisory_xact_lock(hashtextextended('bdongle recap:' || current_schema(), 0))"
            ).fetchone()
            if not lock or not lock[0]:
                return 0
        ids, found = recap.lines(conn, cfg.llm_model, datetime.now(UTC))
        for line in found:
            print(line)
        if args.dry_run or not ids:
            return 0
        if found:
            try:
                alert.post(cfg, found)
            except alert.DeliveryError as exc:
                print(f'bdongle recap: not delivered: {exc}', file=sys.stderr)
                return 1
        conn.execute('update dream_runs set recapped_at = now() where id = any(%s)', (ids,))
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('recap', help='post what the last dreams changed in the lessons (silent if nothing)')
    parser.add_argument('--dry-run', action='store_true', help='print the lines; no post, recapped_at stays null')
    parser.set_defaults(handler=run)
