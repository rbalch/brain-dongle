"""Check the System One deployment with a fixed synthetic request."""

import argparse
import json
import sys
from time import monotonic

import psycopg

from brain_dongle import config, systemone

REQUEST_TIMEOUT = 5.0
from brain_dongle.decisions import APPROVAL_QUESTIONS, APPROVAL_STATE


def _error(message: str) -> int:
    print(f'bdongle decisions: {message}', file=sys.stderr)
    return 1


def _run(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
    except (ValueError, OSError, TypeError):
        return _error('cannot load config; check decision_url and decision_model')
    if cfg.decision_url is None or cfg.decision_model is None:
        return _error('decision_url and decision_model are not configured')
    client = systemone.SystemOneClient(cfg.decision_url, cfg.decision_model, timeout=REQUEST_TIMEOUT)
    start = monotonic()
    try:
        if args.health:
            client.health()
        answers = client.ask(APPROVAL_STATE, APPROVAL_QUESTIONS)
    except systemone.SystemOneError as exc:
        return _error(str(exc))
    if args.health:
        elapsed = (monotonic() - start) * 1000
        print(
            f'{cfg.decision_url} model={cfg.decision_model} status=ok elapsed={elapsed:.1f} ms\n'
            f'Limits: {systemone.MAX_INPUT_TOKENS:,} tokens per read, '
            f'{systemone.MAX_OPTIONS} options per question, {systemone.MAX_QUESTIONS} questions per request'
        )
    else:
        if args.show_request:
            print(json.dumps(client.request_body(APPROVAL_STATE, APPROVAL_QUESTIONS), indent=2))
        print(json.dumps({'model': cfg.decision_model, 'answers': answers}, indent=2))
        print(f'read P(yes)={answers["read"]["noul"]}')
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    decisions = subparsers.add_parser('decisions', help='check the native System One Decision API')
    commands = decisions.add_subparsers(dest='decisions_command', required=True)
    health = commands.add_parser(
        'health', help='check /health and verify the configured model with a synthetic request'
    )
    health.set_defaults(handler=_run, health=True)
    probe = commands.add_parser('probe', help='score a synthetic fixture on /v1/systemone')
    probe.add_argument('--fixture', choices=['approval'], required=True, help='synthetic request to score')
    probe.add_argument('--show-request', action='store_true', help='print the synthetic request JSON')
    probe.set_defaults(handler=_run, health=False)
    listing = commands.add_parser('list', help='list observed decision cases')
    listing.add_argument('--kind', choices=['approval'], required=True)
    listing.add_argument('--limit', type=int, default=10)
    listing.add_argument('--json', action='store_true')
    listing.set_defaults(handler=_inspect)
    show = commands.add_parser('show', help='show an observed decision case')
    show.add_argument('id', type=int)
    show.add_argument('--json', action='store_true')
    show.set_defaults(handler=_inspect)


def _inspect(args: argparse.Namespace) -> int:
    from psycopg.rows import dict_row

    from brain_dongle import db

    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn, conn.cursor(row_factory=dict_row) as cur:
            if args.decisions_command == 'list':
                cur.execute(
                    'select c.id, c.kind, c.evidence, p.model, p.questions, p.probabilities, p.route, '
                    'p.policy_id, v.version as policy_version from decision_cases c '
                    'left join decision_predictions p on p.case_id=c.id '
                    'left join decision_policies v on v.id=p.policy_id '
                    'where c.kind=%s order by c.id desc limit %s',
                    (args.kind, args.limit),
                )
                result = cur.fetchall()
            else:
                cur.execute(
                    'select c.id, c.kind, c.evidence, e.host, e.source_id, '
                    'p.model, p.questions, p.probabilities, p.route, p.error, p.latency_ms, '
                    'p.policy_id, v.version as policy_version from decision_cases c '
                    'join decision_events e on e.id=c.event_id '
                    'left join decision_predictions p on p.case_id=c.id '
                    'left join decision_policies v on v.id=p.policy_id where c.id=%s',
                    (args.id,),
                )
                result = cur.fetchone()
                if result is None:
                    return _error('unknown case')
        print(json.dumps(result, default=str, indent=None if args.json else 2))
        return 0
    except (ValueError, OSError, psycopg.Error):
        return _error('cannot inspect decisions')
