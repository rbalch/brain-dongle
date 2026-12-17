"""Build and inspect private training datasets."""

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import psycopg

from brain_dongle import config, db, decision_extract, train_doctor, training_export, training_sets
from brain_dongle.training_sets import TrainingError


def register(subparsers: argparse._SubParsersAction) -> None:
    train = subparsers.add_parser('train', help='build and verify private training datasets')
    commands = train.add_subparsers(dest='action', required=True)
    build = commands.add_parser('build', help='freeze reviewed coding examples')
    build.add_argument('--domain', choices=['code'], required=True)
    build.add_argument('--through', required=True, help='include evidence through this local day (YYYY-MM-DD)')
    build.add_argument('--dry-run', action='store_true', help='show the proposed manifest without writing it')
    sets = commands.add_parser('sets', help='list saved manifests')
    show = commands.add_parser('show', help='show a manifest and sample provenance')
    show.add_argument('id', type=int, help='set ID from train sets')
    show.add_argument('--examples', type=int, default=0, metavar='N', help='show provenance for the first N examples')
    verify = commands.add_parser('verify', help='check the frozen manifest against current evidence and consent')
    verify.add_argument('id', type=int)
    export = commands.add_parser('export', help='publish a verified dataset on private local disk')
    export.add_argument('id', type=int)
    export.add_argument('--format', choices=['decision', 'chat'], required=True)
    export.add_argument('--out', type=Path, required=True, help='new directory outside Git checkouts')
    status = commands.add_parser('status', help='count saved and invalidated sets')
    doctor = commands.add_parser('doctor', help='inspect Spark readiness without changing services')
    doctor.add_argument('--host', choices=['dgx'], required=True, help='read-only probe target')
    doctor.add_argument('--json', action='store_true', help='print structured JSON')
    doctor.set_defaults(handler=_doctor)
    for command in (build, sets, show, status):
        command.add_argument('--json', action='store_true', help='print structured JSON')
    for command in (build, sets, show, verify, export, status):
        command.set_defaults(handler=_run)


def _doctor(args: argparse.Namespace) -> int:
    try:
        report = train_doctor.report(config.load().train_doctor)
    except (OSError, ValueError, TypeError):
        print('bdongle train doctor: cannot read probe settings', file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report))
    else:
        print(f'Spark readiness · {report["host"]}')
        print(f'BF16 training: {report["bf16_training"]}')
        print(f'NVFP4 serving prerequisites: {report["nvfp4_serving"]}')
        print(f'NVFP4 service: {report["nvfp4_service"]}')
        for name, check in report['checks'].items():
            label = 'BF16 base' if name == 'bf16_base' else name.replace('_', ' ')
            value = f' · {check["value"]}' if check['value'] is not None else ''
            print(f'  {label}: {check["status"]}{value}')
    return int(report['bf16_training'] != 'ready' or report['nvfp4_serving'] != 'ready')


def _print_manifest(result: dict) -> None:
    title = f'Set {result["id"]}' if result['id'] is not None else 'Dry run'
    print(f'{title} · {result["domain"]} · cutoff {result["cutoff"]} (exclusive) · {result["manifest_hash"]}')
    for split in training_sets.SPLITS:
        period = result['boundaries'][split]
        print(f'  {split} {result["counts"][split]} · {period["start"] or "earliest"} to {period["end"]}')
    exclusions = result['exclusions']
    print(f'  excluded {len(exclusions)}')
    for row in exclusions:
        print(f'  case {row["case_id"]} · {row["reason"]}')
    for row in result.get('examples', ()):
        print(f'  case {row["case_id"]} · {row["split"]} · label {row["label"]} · {row["content_hash"]}')


def _run(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            return _dispatch(args, conn)
    except (TrainingError, decision_extract.ExtractError) as exc:
        print(f'bdongle train: {exc}', file=sys.stderr)
    except (psycopg.Error, OSError, ValueError, TypeError):
        print('bdongle train: cannot read training data; check the database, migrations and config', file=sys.stderr)
    return 1


def _dispatch(args: argparse.Namespace, conn: psycopg.Connection) -> int:
    result: dict[str, Any]
    match args.action:
        case 'build':
            result = training_sets.build(conn, decision_extract.parse_cutoff(args.through), dry_run=args.dry_run)
        case 'sets':
            result = {'sets': training_sets.listing(conn)}
        case 'show':
            if args.examples < 0:
                raise TrainingError('examples must be zero or greater')
            with conn.transaction():
                manifest, members, digest = training_sets.load(conn, args.id)
            result = {**manifest, 'id': args.id, 'manifest_hash': digest, 'examples': members[: args.examples]}
        case 'verify':
            with conn.transaction():
                _, digest, examples = training_sets.verify(conn, args.id)
            print(f'Verified set {args.id} · {len(examples)} examples · {digest}')
            return 0
        case 'export':
            rows = training_export.export(conn, args.id, args.format, args.out)
            print(f'Exported {rows} {args.format} examples from set {args.id}')
            return 0
        case 'status':
            result = training_sets.status(conn)
        case _:
            raise TrainingError('choose a train command')
    if args.json:
        print(json.dumps(result))
    elif args.action == 'sets':
        if not result['sets']:
            print('No training sets')
        for saved in result['sets']:
            counts = ' '.join(f'{key} {saved["counts"][key]}' for key in training_sets.SPLITS)
            print(f'Set {saved["id"]} · {saved["cutoff"]} · {counts} · {saved["manifest_hash"]}')
    elif args.action == 'status':
        print(
            f'Training sets {result["sets"]} · invalidated sets {result["invalidated"]}'
            f' · invalidated examples {result["invalidated_examples"]}'
        )
    else:
        _print_manifest(result)
    return 0
