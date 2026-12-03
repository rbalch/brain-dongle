"""`bdongle search`: find episodes by words."""

import argparse
from typing import Any

from brain_dongle import config, db, episodes, search
from brain_dongle.commands.episodes import _parse_date, format_line
from brain_dongle.commands.show import _non_negative


def _run(parser: argparse.ArgumentParser) -> Any:
    def handler(args: argparse.Namespace) -> int:
        if not args.query.strip():
            parser.error('the query is empty')
        cfg = config.load()
        filters = episodes.Filters(args.project, args.since, args.corrected)
        with db.connect(cfg.database_url) as conn:
            hits = search.text_search(conn, args.query, filters, args.limit)
        if not hits and args.limit > 0:
            print('no episodes match')
        for hit in hits:
            print(format_line(hit.row, marker=f' [{hit.side}]'))
        return 0

    return handler


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('search', help='find episodes by words (full text over whole episodes)')
    parser.add_argument('query', help='words, "quoted phrases", -excluded')
    parser.add_argument('--project', help='case-insensitive substring of the project')
    parser.add_argument('--since', type=_parse_date, help='YYYY-MM-DD (UTC, inclusive)')
    parser.add_argument('--corrected', action='store_true', help='only episodes with corrections')
    parser.add_argument('--limit', type=_non_negative, default=10, help='hits to show (default 10)')
    parser.set_defaults(handler=_run(parser))
