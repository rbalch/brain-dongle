"""Local owner controls for the console and the scheduled watch runner."""

import json
import re
import subprocess
import sys
import tomllib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import psycopg

from brain_dongle import config, db
from brain_dongle.console import ConsoleService
from brain_dongle.console.boxes import DEFAULT_POLICY, INTERVAL
from brain_dongle.console.connection import NAME, endpoint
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


SSH_HELP = 'Check the SSH endpoint, login and key outside the console, then rerun setup.'
REASONS = {
    'ssh': SSH_HELP,
    'overdue': 'Roster overdue. Run bdongle console refresh.',
    'reading': 'Waiting for the current roster.',
    'python': 'Check that python3 is on the SSH login path.',
    'login': 'SSH login changed. ' + SSH_HELP,
    'socket': 'Check Herdr and its socket on this login.',
    'invalid': 'Herdr returned an invalid snapshot.',
    'herdr_missing': 'Check that herdr is on the SSH login path.',
}


def show_box(row):
    target = row['target']
    print(f'Box {row["id"]}  {row["company"]}  {target["alias"]}  {row["state"]}  {row["status"]}')
    print(f'{target["user"]}@{target["host"]}:{target["port"]}  Last success {row["last_success"] or "never"}')
    print(f'Expires {row["expires"]}')
    if row['status'] != 'ok':
        print(REASONS.get(row['reason'], 'No current roster.'))
        return
    print(f'{len(row["roster"])} agents')
    for agent in row['roster']:
        print('  ', *(agent[k] for k in ('agent', 'state', 'herdr_session', 'workspace_id', 'tab_id', 'pane_id')))
        if agent.get('worktree'):
            print('    ', agent['worktree'], agent.get('branch', ''), agent.get('head', ''))
    for tab in row['layout'].get('tabs', []):
        print('  Tab', tab['workspace_id'], tab['tab_id'], tab.get('label', ''))
    for pane in row['layout'].get('panes', []):
        if 'progress' in pane:
            print('  Seshat', pane['pane_id'], json.dumps(pane['progress']))


def setup_box(service, alias):
    resolved = endpoint(service.box.resolve(alias))
    print(f'Box {alias}  {resolved["user"]}@{resolved["host"]}:{resolved["port"]}')
    previous = next((r for r in service.boxes() if r['target']['alias'] == alias), None)
    if previous:
        if endpoint(previous['target']) != resolved:
            print(SSH_HELP, file=sys.stderr)
            return 1
        key = previous['id']
    else:
        company = input('Company > ').strip()
        if not fields({'company': company}, 'company'):
            print('Enter a company name.', file=sys.stderr)
            return 1
        expires = service.now() + timedelta(days=30)
        print(f'{company} · Read now, on refresh and every {INTERVAL}s when the poller runs, until {expires}.')
        print('Keep the SSH identity and latest Herdr IDs, agent states, folders, branches, commits and Seshat counts.')
        print('No pane text, messages, Slack, model calls or work assignments. Background delivery is off.')
        if input('Type approve to register this box > ') != 'approve':
            print('No change.')
            return 0
        target = service.box.verify_host(resolved)
        if endpoint(target) != resolved:
            print(SSH_HELP, file=sys.stderr)
            return 1
        try:
            key = service.register_box(
                target=target | {'company': company}, policy=DEFAULT_POLICY, personal={}, until=expires
            )
        except ValueError:
            print('Check for an existing login or conflicting company in console list.', file=sys.stderr)
            return 1
    service.read_box(key)
    current = next((r for r in service.boxes() if r['id'] == key), None)
    if not current:
        return 1
    show_box(current)
    return int(current['status'] != 'ok')


def is_file(value):
    path = Path(value)
    return not NAME.fullmatch(value) or value.lower().endswith('.toml') or path.exists() or path.is_symlink()


def show_jobs(service):
    jobs = service.jobs()
    if not jobs:
        print('No tracked jobs.')
    for job in jobs:
        owner = job['owner']
        state = 'Outcome unknown' if job['state'] == 'unknown' else job['state']
        print(f'Job {job["id"]}  {job["company"]}  {state}  {owner["agent"]} on {owner["alias"]}')
        print(f'Expires {job["expires"]}')
        for event in job['events']:
            source = event['source']
            who = 'Owner' if 'terminal' in source or source.get('owner') else f'{source["agent"]} on {source["alias"]}'
            if 'to' in source:
                who += f' to {source["to"]["agent"]} on {source["to"]["alias"]}'
            print(f'  {event["occurred"]}  {who}  {event["kind"]}  {json.dumps(event["body"], ensure_ascii=False)}')


def handle(args):
    try:
        cfg = config.load()
        with db.connect(cfg.database_url) as conn:
            service = ConsoleService(conn, box=SSHBox())
            action = args.console_action
            if action == 'setup':
                if is_file(args.path):
                    setup(service, Path(args.path))
                else:
                    try:
                        code = setup_box(service, args.path)
                        if (
                            not code
                            and sys.stdin.isatty()
                            and sys.stdout.isatty()
                            and any(row['target']['alias'] == args.path for row in service.boxes())
                        ):
                            from brain_dongle.console.terminal import run

                            run(service)
                        return code
                    except (subprocess.SubprocessError, OSError, ValueError):
                        print(SSH_HELP, file=sys.stderr)
                        return 1
            elif action == 'jobs':
                show_jobs(service)
            elif action in ('list', 'refresh'):
                if action == 'refresh':
                    for box in service.boxes():
                        service.read_box(box['id'])
                boxes = service.boxes()
                for box in boxes:
                    show_box(box)
                watches = service.watches()
                if not watches and not boxes:
                    print('Use bdongle console setup SSH-NAME or bdongle console setup FILE.')
                for w in watches:
                    show(w)
            elif action == 'poll':
                service.poll()
                if any(w['policy']['phone'] != 'off' and w['state'] == 'active' for w in service.watches()):
                    from brain_dongle.console.phone import notify

                    notify(service, cfg)
            elif action in ('pause', 'resume', 'cancel', 'revoke'):
                grants = service.boxes() if args.box else service.watches()
                w = next((w for w in grants if w['id'] == args.id), None)
                if not w:
                    print('Grant unavailable.', file=sys.stderr)
                    return 1
                if action == 'revoke':
                    service.revoke(w['company'])
                elif args.box:
                    service.control_box(args.id, action)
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
    actions.add_parser('setup', help='register an SSH box or a TOML watch').add_argument(
        'path', metavar='SSH-NAME|FILE'
    )
    actions.add_parser('jobs', help='show tracked jobs and their history')
    actions.add_parser('refresh', help='read and list current box rosters')
    actions.add_parser('poll', help='run due checks and send permitted alerts')
    actions.add_parser('list', help='show grants, capabilities and last contact')
    for name, desc in [
        ('pause', 'suspend a watch'),
        ('resume', 'resume within the original grant'),
        ('cancel', 'delete a watch and its content'),
        ('revoke', 'delete all watches for the same company'),
        ('receipt', 'check a decision receipt without sending again'),
    ]:
        command = actions.add_parser(name, help=desc)
        if name != 'receipt':
            command.add_argument('--box', action='store_true', help='use a box ID instead of a watch ID')
        command.add_argument('id', type=int, metavar='ITEM' if name == 'receipt' else 'ID')
