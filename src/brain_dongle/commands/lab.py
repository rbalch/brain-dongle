"""Private practice and coverage commands."""

import argparse
import curses
import json
import sys
from collections.abc import Mapping
from typing import Any

import psycopg

from brain_dongle import (
    config,
    db,
    practice_cases,
    practice_comparison,
    practice_coverage,
    practice_prompts,
    practice_score,
    practice_tags,
    practice_views,
)
from brain_dongle.commands.show import clean


def collect(args: argparse.Namespace) -> int:
    try:
        with db.connect(config.load().database_url) as conn:
            counts, ids, conflicts = practice_cases.collect(conn, args.dry_run, summary=args.summary)
    except (Exception, KeyboardInterrupt):
        if not args.summary:
            raise
        print('Practice collection failed.', file=sys.stderr)
        return 1
    for name in (
        'source',
        'new',
        'duplicate',
        'conflict',
        'unsupported',
        'unresolved',
        'unmatched_reports',
        'direct',
        'wrappers',
        'other_wrappers',
        'questions',
    ):
        print(f'{name}: {counts[name]}')
    if not args.summary:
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
        tags = practice_tags.history(conn, args.id) if row is not None else []
        predictions = conn.execute(
            'select prompt_id, model, result, probability_allow, latency_ms from practice_predictions where case_id=%s order by id',
            (args.id,),
        ).fetchall()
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
            'tags': tags,
            'predictions': predictions,
        },
        ensure_ascii=True,
        indent=2,
    )
    print(text.replace('\x7f', '\\u007f'))
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('lab', help='private practice and evidence coverage')
    commands = parser.add_subparsers(dest='lab_command')
    watch_parser = commands.add_parser('watch', help='follow practice cases')
    watch_parser.add_argument('--prompt', type=int)
    watch_parser.set_defaults(handler=watch)
    collect_parser = commands.add_parser('collect', help='collect saved requests')
    collect_parser.add_argument('--dry-run', action='store_true')
    collect_parser.add_argument('--summary', action='store_true', help='print fixed counters only')
    collect_parser.set_defaults(handler=collect)
    show_parser = commands.add_parser('show', help='show one practice case')
    show_parser.add_argument('id')
    show_parser.set_defaults(handler=show)
    prompt_parser = commands.add_parser('prompt', help='show or edit private practice instructions')
    prompt_parser.add_argument('--edit', action='store_true')
    prompt_parser.set_defaults(handler=prompt)
    predict_parser = commands.add_parser('predict', help='predict one saved case')
    predict_parser.add_argument('id')
    predict_parser.add_argument('--prompt', type=int, required=True)
    predict_parser.add_argument('--retry', action='store_true')
    predict_parser.set_defaults(handler=predict)
    compare_parser = commands.add_parser('compare', help='compare saved practice prompts')
    compare_parser.add_argument('old', nargs='?', type=int)
    compare_parser.add_argument('new', nargs='?', type=int)
    compare_parser.add_argument('--limit', type=_positive_limit, default=20)
    compare_parser.add_argument('--show', type=int)
    compare_parser.set_defaults(handler=compare)
    score_parser = commands.add_parser('score', help='score the saved Tag batch or reopen a private run')
    score_parser.add_argument('--show', type=int, metavar='ID', help='read a saved run without model access')
    score_parser.add_argument('--json', action='store_true')
    score_parser.set_defaults(handler=score)
    practice_coverage.register(commands)
    tag_parser = commands.add_parser('tag', help='tag saved requests in private')
    batch = tag_parser.add_mutually_exclusive_group()
    batch.add_argument('--limit', type=_positive_limit, default=5, help='size of a new batch (default 5)')
    batch.add_argument('--resume', action='store_true', help='continue the existing batch')
    tag_parser.add_argument('--sample', choices=('varied', 'recent'), default='varied')
    tag_parser.set_defaults(handler=tag)


def tag(args: argparse.Namespace, *, predictions: Mapping[str, str | practice_tags.Prediction] | None = None) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('bdongle lab tag needs an interactive terminal', file=sys.stderr)
        return 1
    try:
        with db.connect(config.load().database_url) as conn:
            batch = practice_tags.Batch(conn, resume=args.resume, limit=args.limit, sample=args.sample)
            batch.review(
                predictions if predictions is not None else batch.saved_predictions(config.load().decision_model or '')
            )
    except practice_tags.TagError as exc:
        print(f'bdongle lab tag: {exc}', file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    except (psycopg.Error, curses.error, OSError, ValueError):
        print('bdongle lab tag: could not read or save the practice review; use --resume', file=sys.stderr)
        return 1
    return 0


def _positive_limit(value: str) -> int:
    limit = int(value)
    if limit < 1:
        raise argparse.ArgumentTypeError('limit must be positive')
    return limit


def prompt(args: argparse.Namespace) -> int:
    with db.connect(config.load().database_url) as conn:
        return 0 if practice_prompts.show(conn, args.edit) else 1


def predict(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        return 0 if practice_prompts.predict(conn, cfg, args.id, args.prompt, args.retry) else 1


def compare(args: argparse.Namespace) -> int:
    cfg = config.load()
    try:
        with db.connect(cfg.database_url) as conn:
            if args.show is not None:
                if args.old is not None or args.new is not None:
                    raise ValueError('Use --show alone')
                run = args.show
                snapshot = practice_comparison.load(conn, run)
            else:
                if args.old is None or args.new is None:
                    raise ValueError('Select two prompt versions')
                run, snapshot = practice_comparison.create(conn, cfg, args.old, args.new, args.limit)
            snapshot['run_id'] = run
            for case in snapshot['cases']:
                case['stale'] = practice_comparison.stale(conn, case)
        if sys.stdin.isatty() and sys.stdout.isatty():
            practice_views.run(cfg, 2, snapshot=snapshot)
        else:
            comparison_report(run, snapshot)
    except ValueError as exc:
        print(f'bdongle lab compare: {exc}')
        return 1
    return 0


def comparison_report(run, snapshot):
    cases = snapshot['cases']
    comparable = [case for case in cases if all(p['result'] in ('allow', 'ask') for p in case['predictions'])]
    print(f'Comparison {run}: {len(comparable)} comparable of {len(cases)} selected')
    print('Selected practice sample; it may include examples used to edit prompts and cannot measure general accuracy.')
    for title, tag, result in (('Unwanted allows', 'ask', 'allow'), ('Extra prompts', 'allow', 'ask')):
        counts = [
            sum(case['tag'] == tag and case['predictions'][side]['result'] == result for case in comparable)
            for side in (0, 1)
        ]
        print(f'{title}: {counts[0]} → {counts[1]}')
    for side in (0, 1):
        for result in ('error', 'abstain', 'skip'):
            print(
                f'Version {snapshot["prompts"][side]} {result}: {sum(case["predictions"][side]["result"] == result for case in cases)}'
            )
    print('Command | Original | Revised | Your answer')
    for case in sorted(cases, key=lambda case: case['predictions'][0]['result'] == case['predictions'][1]['result']):
        source = practice_comparison.request_for(case)
        answers = [prediction['result'] for prediction in case['predictions']]
        flags = (' stale' if case['stale'] else '') + (
            ' missing' if any(answer not in ('allow', 'ask') for answer in answers) else ''
        )
        if case['tag'] == 'ask' and answers == ['ask', 'allow']:
            flags += ' new unwanted allow'
        print(
            f'{clean(case["id"])} {clean(source.get("command", "unknown"))} | {answers[0]} | {answers[1]} | {case["tag"]}{flags}'
        )


def watch(args: argparse.Namespace) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('bdongle lab watch needs an interactive terminal', file=sys.stderr)
        return 1
    cfg = config.load()
    try:
        with db.connect(cfg.database_url, connect_timeout=2) as conn:
            row = conn.execute(
                'select id from practice_prompts where (%s::integer is null or id=%s) order by id desc limit 1',
                (args.prompt, args.prompt),
            ).fetchone()
        if row is None and args.prompt is not None:
            print('Unknown practice prompt.', file=sys.stderr)
            return 1
        practice_views.run(cfg, 3, prompt_id=row[0] if row else None)
    except KeyboardInterrupt:
        return 130
    except (psycopg.Error, curses.error, OSError, ValueError) as exc:
        print(f'bdongle lab watch: {exc}', file=sys.stderr)
        return 1
    return 0


def score(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            run_id = args.show if args.show is not None else practice_score.run(conn, cfg)
            report = practice_score.report(conn, run_id)
    except practice_score.ScoreError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (psycopg.Error, OSError, ValueError):
        print('Could not read or save the private score.', file=sys.stderr)
        return 1
    print(json.dumps(report, sort_keys=True) if args.json else practice_score.render(report))
    return 0
