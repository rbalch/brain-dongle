"""`bdongle db`: database maintenance."""

import argparse
from typing import Any

from brain_dongle import config, db


def migrate(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        applied = db.migrate(conn, db.default_migrations_dir())
    for version in applied:
        print(f'applied {version}')
    if not applied:
        print('up to date')
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('db', help='database commands')
    sub = parser.add_subparsers(dest='db_command', metavar='<subcommand>', required=True)
    migrate_parser = sub.add_parser('migrate', help='apply pending SQL migrations')
    migrate_parser.set_defaults(handler=migrate)
