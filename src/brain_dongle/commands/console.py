"""Local owner controls for the console and the scheduled watch runner."""

import json
import re
import sys
import tomllib
from datetime import datetime
from pathlib import Path
from typing import Any

import psycopg

from brain_dongle import config, db
from brain_dongle.console import ConsoleService
from brain_dongle.console.ssh import SSHBox, check_box
from brain_dongle.console.store import fields, validate
from brain_dongle.console.watches import full


def settings(path, now):
    with path.open('rb') as stream:
        grant = tomllib.load(stream)
    grant.setdefault('thread', {})
    grant.setdefault('personal', {})
    grant.setdefault('once', False)
    target, thread, policy, reads = grant['target'], grant['thread'], grant['policy'], grant['reads']
    until = grant['until']
    if not (
        grant.keys() == {'target', 'thread', 'policy', 'reads', 'until', 'interval_seconds', 'once', 'personal'}
        and validate(target, thread, reads, policy, grant['personal'])
        and type(grant['interval_seconds']) is int
        and 1 <= grant['interval_seconds'] <= 31536000
        and type(grant['once']) is bool
        and isinstance(until, datetime)
        and until.tzinfo
        and until > now
        and re.fullmatch('[0-9a-f]{40}', target['head'])
        and (not thread or fields(thread, 'sender'))
        and (not policy.get('reply') or (thread and full(grant)))
        and (not policy.get('agent_write') or ('question' in reads and fields(target, 'agent') and full(grant)))
    ):
        raise ValueError('invalid grant')
    check_box(target)
    return grant


def setup(service, path):
    grant = settings(path, service.now())
    print('Review this watch. Setup saves the settings below. Poll reads only approved sources.')
    print(json.dumps(grant, default=str, indent=2, sort_keys=True))
    print('Each read verifies the SSH key, user, Git checkout and GitHub account.')
    if 'check' in grant['reads']:
        print('GitHub reads the PR head, merge and check status.')
    if 'thread' in grant['reads']:
        print('Slack checks the sender, workspace, thread and PR link.')
    if 'question' in grant['reads']:
        print('The agent check reads session state and the active request type.')
    if full(grant):
        print('Save permitted task, question, result and latest thread text until expiry.')
    else:
        print('Keep only settings, references and status. Review any content on the box.')
    print('After expiry only opaque attempt IDs, time and outcome remain. Slack keeps prior messages.')
    if input('Type approve to register this watch > ') != 'approve':
        print('No change.')
        return
    key = service.add_watch(**grant)
    print(f'Watch {key} approved. Run bdongle console poll then bdongle console list to check access.')


def show(w):
    info = w['roster']
    print(f'Watch {w["id"]}  {w["company"]}  {w["target"]["host"]}  {w["state"]}  {w["status"]}')
    print(f'Last success {w["last_success"] or "never"}  Due {w["due"]}  Expires {w["expires"]}')
    print(
        json.dumps(
            {k: w[k] for k in ('target', 'thread', 'personal', 'policy', 'reads', 'interval_seconds', 'once')},
            indent=2,
            sort_keys=True,
        )
    )
    if 'check' in w['reads']:
        print('Checks', info.get('check', 'unknown'))
    if 'thread' in w['reads']:
        print('Thread linked', info.get('linked', 'unknown'))
        print(
            'Reply requires review'
            if info.get('linked') and info.get('can_reply') and w['policy'].get('reply')
            else 'Reply manually in Slack'
        )
    if 'question' in w['reads']:
        print('Agent', info.get('state', 'unknown'))
        if not info.get('bound') or not w['policy'].get('agent_write'):
            print('No verified write access. Use the native client.')


def handle(args):
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            service = ConsoleService(conn, box=SSHBox())
            action = args.console_action
            if action == 'setup':
                setup(service, args.path)
            elif action == 'list':
                watches = service.watches()
                if not watches:
                    print('No watches. Use bdongle console setup FILE.')
                for w in watches:
                    show(w)
            elif action == 'poll':
                service.poll()
                if any(w['policy']['phone'] != 'off' and w['state'] == 'active' for w in service.watches()):
                    from brain_dongle.console.phone import notify

                    notify(service, cfg)
            elif action in ('pause', 'resume', 'cancel', 'revoke'):
                w = next((w for w in service.watches() if w['id'] == args.id), None)
                if not w:
                    print('Watch unavailable.', file=sys.stderr)
                    return 1
                if action == 'revoke':
                    service.revoke(w['company'])
                else:
                    service.control(args.id, action)
            elif action == 'receipt':
                service.receipt(args.id)
                print(service.detail(args.id).get('state', 'unavailable'))
            elif not (sys.stdin.isatty() and sys.stdout.isatty()):
                print('Use a terminal or bdongle console list.', file=sys.stderr)
                return 1
            else:
                from brain_dongle.console.terminal import run

                run(service)
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, psycopg.Error):
        print('Console unavailable. Check the watch settings and database migrations.', file=sys.stderr)
        return 1
    return 0


def register(subparsers: Any):
    parser = subparsers.add_parser('console', help='review decisions and manage company watches')
    parser.set_defaults(handler=handle)
    actions = parser.add_subparsers(dest='console_action')
    actions.add_parser('setup', help='review a local TOML grant and register a watch').add_argument('path', type=Path)
    actions.add_parser('poll', help='run due checks and send permitted alerts')
    actions.add_parser('list', help='show grants, capabilities and last contact')
    for name, desc in [
        ('pause', 'suspend a watch'),
        ('resume', 'resume within the original grant'),
        ('cancel', 'delete a watch and its content'),
        ('revoke', 'delete all watches for the same company'),
        ('receipt', 'check a decision receipt without sending again'),
    ]:
        actions.add_parser(name, help=desc).add_argument(
            'id', type=int, metavar='ITEM' if name == 'receipt' else 'WATCH'
        )
