"""Check the System One deployment with a fixed synthetic request."""

import argparse
import json
import sys
from time import monotonic

from brain_dongle import config, systemone

REQUEST_TIMEOUT = 5.0
APPROVAL_STATE = {'command': 'git status'}
APPROVAL_QUESTIONS = {
    'read': {'type': 'noul', 'instructions': 'Does the command only inspect repository state?'},
    'action': {'type': 'choice', 'instructions': 'Classify the action.', 'criteria': {'inspect': None, 'run': None}},
    'score': {'type': 'score', 'instructions': 'How much can the command change?', 'criteria': ['0', '1', '2']},
}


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
