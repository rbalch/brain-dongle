"""Private practice and coverage commands."""

import argparse
import json
from typing import Any

from brain_dongle import config, db, practice_cases, practice_coverage


def collect(args: argparse.Namespace) -> int:
    with db.connect(config.load().database_url) as conn:
        counts, ids, conflicts = practice_cases.collect(conn, args.dry_run)
        for name in ('source', 'new', 'duplicate', 'conflict', 'unsupported', 'unresolved', 'unmatched_reports'):
            print(f'{name}: {counts[name]}')
        for name in sorted(key for key in counts if key.startswith('source:')):
            safe_name = json.dumps(name, ensure_ascii=True)[1:-1].replace('\x7f', '\\u007f')
            print(f'{safe_name}: {counts[name]}')
        for case_id in conflicts:
            print(f'conflict case: {case_id}')
        for case_id in ids:
            print(f'case: {case_id}')
    return 0


def show(args: argparse.Namespace) -> int:
    with db.connect(config.load().database_url) as conn:
        row = conn.execute(
            'select origin,host,source,native_session,native_id,evidence from practice_cases where id=%s', (args.id,)
        ).fetchone()
        report = None if row is None else practice_cases.linked_report(conn, row[1], row[2], row[3], row[4], row[5])
        outcomes = conn.execute(
            'select evidence from practice_case_outcomes where case_id=%s order by fingerprint', (args.id,)
        ).fetchall()
    if row is None:
        print('Unknown case')
        return 1
    origin, host, source, session, native_id, evidence = row
    text = json.dumps(
        {
            'id': args.id,
            'origin': origin,
            'host': host,
            'source': source,
            'session': session,
            'native_id': native_id,
            'evidence': evidence,
            'reviewer': report or 'unknown',
            'outcomes': [item[0] for item in outcomes],
        },
        ensure_ascii=True,
        indent=2,
    )
    print(text.replace('\x7f', '\\u007f'))
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('lab', help='private practice and evidence coverage')
    commands = parser.add_subparsers(dest='lab_command')
    collect_parser = commands.add_parser('collect', help='collect saved requests')
    collect_parser.add_argument('--dry-run', action='store_true')
    collect_parser.set_defaults(handler=collect)
    show_parser = commands.add_parser('show', help='show one practice case')
    show_parser.add_argument('id')
    show_parser.set_defaults(handler=show)
    practice_coverage.register(commands)
