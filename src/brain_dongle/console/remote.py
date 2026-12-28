"""Fixed program for python3 -I on the company box. Only stdin carries data."""

import http.client
import json
import os
import pwd
import re
import shutil
import subprocess
import sys
import time
from contextvars import ContextVar
from pathlib import Path
from urllib.parse import urlencode

deadline = ContextVar('deadline', default=float('inf'))


def fresh():
    if time.time() >= deadline.get():
        raise TimeoutError('watch expired')


def run(*argv, payload=None):
    fresh()
    return subprocess.run(
        argv,
        input=json.dumps(payload),
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        check=True,
        timeout=8,
    ).stdout.rstrip('\n')


def slack(method, **params):
    conn = http.client.HTTPSConnection('slack.com', timeout=6)
    headers = {
        'Authorization': 'Bearer ' + os.environ['BDONGLE_COMPANY_SLACK_TOKEN'],
        'Content-Type': 'application/x-www-form-urlencoded',
    }
    try:
        fresh()
        conn.request('POST', '/api/' + method, urlencode(params), headers)
        response = conn.getresponse()
        data = json.loads(response.read())
        if not data.get('ok'):
            raise ValueError('Slack unavailable')
        return data
    finally:
        conn.close()


def thread_fact(thread, full):
    data = slack('conversations.replies', channel=thread['channel'], ts=thread['ts'], limit=15)
    rows = data['messages']
    if not rows or rows[0]['ts'] != thread['ts'] or data.get('has_more'):
        return {'linked': False}
    url = f'https://github.com/{thread["pr_remote"]}/pull/{thread["pr"]}'
    linked = any(re.search(r'(?:^|[\s<])' + re.escape(url) + r'(?=$|[\s>|])', row.get('text', '')) for row in rows)
    result = {'linked': linked}
    if full:
        result['message'] = rows[-1].get('text', '')[:2000]
        result['message_ts'] = rows[-1]['ts']
    return result


def herdr(target, rows):
    matches = [
        row for row in rows if row.get('session_id') == target['session'] and row.get('cwd') == target['worktree']
    ]
    if len(matches) != 1:
        return {'state': 'ambiguous' if matches else 'missing'}
    state = matches[0].get('status')
    return {'state': state if state in ('waiting', 'working', 'idle') else 'missing'}


def agent(request):
    target = request['target']
    info = {'state': 'missing'}
    if shutil.which('herdr'):
        data = json.loads(run('herdr', 'agent', 'list'))
        info = herdr(target, data['result']['agents'])
    if info['state'] == 'ambiguous' or not shutil.which('bdongle-agent'):
        return info
    # A pane cannot prove which question is active. Only a client that
    # checks an open request atomically may advertise this protocol.
    answer = json.loads(run('bdongle-agent', 'inspect', payload=target))
    if answer.get('target') != target or answer.get('protocol') != 'bound-question-v1':
        return {'state': 'changed'}
    if answer.get('state') in ('working', 'waiting', 'idle'):
        info = {'state': answer['state'], 'bound': answer.get('kind') in ('instruction', 'answer')}
        if request['full']:
            for field in ('task', 'question_text', 'result'):
                if isinstance(answer.get(field), str):
                    info[field] = answer[field][:2000]
    return info


def github(endpoint):
    return json.loads(run('gh', 'api', '--hostname', 'github.com', endpoint))


def checkout(t):
    root = t['worktree']

    def git(*args):
        return run('git', '-C', root, *args)

    remote = t['remote']
    return (
        pwd.getpwuid(os.getuid()).pw_name == t['user']
        and str(Path(root).resolve()) == root
        and git('rev-parse', '--show-toplevel') == root
        and git('remote', 'get-url', 'origin').removesuffix('.git')
        in ('git@github.com:' + remote, 'https://github.com/' + remote, 'ssh://git@github.com/' + remote)
        and git('branch', '--show-current') == t['branch']
        and git('rev-parse', 'HEAD') == t['head']
        and github('user')['login'] == t['account']
    )


def read(request):
    target = request['target']
    if not checkout(target):
        return {'status': 'changed'}
    facts = {'status': 'ok'}
    if 'check' in request['reads']:
        repo = 'repos/' + target['remote']
        pr = github(f'{repo}/pulls/{target["pr"]}')
        if (
            pr['head']['sha'] != target['head']
            or pr['head']['ref'] != target['branch']
            or pr['head']['repo']['full_name'] != target['remote']
            or pr['base']['repo']['full_name'] != target['remote']
            or pr['number'] != target['pr']
        ):
            return {'status': 'changed'}
        checks = github(f'{repo}/commits/{target["head"]}/check-runs?per_page=100')
        runs = checks['check_runs']
        conclusions = [r['conclusion'] for r in runs]
        failed = any(c in ('failure', 'timed_out', 'cancelled', 'action_required') for c in conclusions)
        passed = runs and len(runs) == checks['total_count'] and all(c == 'success' for c in conclusions)
        facts.update(
            check='failed' if failed else 'passed' if passed else 'unknown',
            merged=bool(pr['merged']),
            deployment='unknown',
        )
    if 'thread' in request['reads']:
        thread = request['thread']
        who = slack('auth.test')
        if who['team_id'] != thread['workspace'] or who['user_id'] != thread['sender']:
            return {'status': 'changed'}
        facts.update(thread_fact(thread, request['full']))
    if 'question' in request['reads']:
        facts.update(agent(request))
    return facts


def handle(request):
    if time.time() >= request['deadline']:
        return {'status': 'expired'}
    if request['op'] == 'read':
        token = deadline.set(request['deadline'])
        try:
            return read(request)
        finally:
            deadline.reset(token)
    return {'status': 'disabled'}


if __name__ == '__main__':
    try:
        print(json.dumps(handle(json.load(sys.stdin))))
    except (
        ValueError,
        OSError,
        KeyError,
        IndexError,
        AttributeError,
        TypeError,
        http.client.HTTPException,
        subprocess.SubprocessError,
    ):
        print('{"status":"unknown"}')
