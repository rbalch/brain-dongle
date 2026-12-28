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
    env = os.environ.copy()
    env.pop('BDONGLE_COMPANY_SLACK_TOKEN', None)
    if argv[0] != 'gh':
        for key in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN'):
            env.pop(key, None)
    return subprocess.run(
        argv,
        env=env,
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
        if method == 'auth.test':
            scopes = response.getheader('X-OAuth-Scopes', '').split(',')
            data['can_reply'] = 'chat:write' in {scope.strip() for scope in scopes}
        return data
    finally:
        conn.close()


def thread_fact(thread, full):
    data = slack('conversations.replies', channel=thread['channel'], ts=thread['ts'], limit=15)
    rows = data['messages']
    if not rows or rows[0]['ts'] != thread['ts'] or data.get('has_more'):
        return {'linked': False}
    if thread.get('sender'):
        rows = [row for row in rows if row.get('user') != thread['sender']]
        if not rows:
            return {'linked': False}
    url = f'https://github.com/{thread["pr_remote"]}/pull/{thread["pr"]}'
    linked = any(
        re.search(r'(?:^|[\s<])' + re.escape(url) + r'(?=$|[\s>|])', row.get('text', '')) for row in data['messages']
    )
    result = {'linked': linked}
    if full:
        message = rows[-1].get('text', '')
        if len(message) > 2000:
            return {'linked': linked, 'incomplete': True}
        result['message'] = message
        result['message_ts'] = rows[-1]['ts']
    return result


def herdr(target, rows):
    matches = []
    for row in rows:
        ref = row.get('agent_session') or {}
        if (
            ref.get('kind') == 'id'
            and ref.get('value') == target['session']
            and ref.get('agent') == row.get('agent')
            and row.get('agent')
            and (not target.get('agent') or row['agent'].casefold() == target['agent'].casefold())
            and (row.get('foreground_cwd') or row.get('cwd')) == target['worktree']
        ):
            matches.append(row)
    if len(matches) != 1:
        return {'state': 'ambiguous' if matches else 'missing'}
    state = matches[0].get('agent_status')
    return {
        'state': {'working': 'working', 'idle': 'idle', 'blocked': 'waiting', 'unknown': 'unknown'}.get(
            state, 'missing'
        )
    }


def agent(request):
    target = request['target']
    info = {'state': 'missing'}
    if shutil.which('herdr'):
        try:
            data = json.loads(run('herdr', 'agent', 'list'))
            info = herdr(target, data['result']['agents'])
        except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError, AttributeError):
            return {'state': 'unknown'}
    if info['state'] == 'ambiguous' or not shutil.which('bdongle-agent'):
        return info
    # A pane cannot prove which question is active. Only a client that
    # checks an open request atomically may advertise this protocol.
    answer = json.loads(run('bdongle-agent', 'inspect', payload=target))
    if answer.get('target') != target or answer.get('protocol') != 'bound-question-v1':
        return {'state': 'changed'}
    if answer.get('state') in ('working', 'waiting', 'idle'):
        info = {'state': answer['state'], 'bound': answer.get('kind') in ('instruction', 'answer')}
        if info['bound']:
            info['operation'] = answer['kind']
        if request['full']:
            for field in ('task', 'question_text', 'result'):
                if isinstance(answer.get(field), str):
                    if len(answer[field]) > 2000:
                        return {'state': answer['state'], 'incomplete': True}
                    info[field] = answer[field]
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
        facts['can_reply'] = who.get('can_reply') is True
        facts.update(thread_fact(thread, request['full']))
    if 'question' in request['reads']:
        facts.update(agent(request))
    return facts


def matches(facts, evidence):
    current = facts.copy()
    if 'state' in current:
        current.setdefault('bound', False)
    if current.get('linked') is False:
        current.pop('message', None)
        current.pop('message_ts', None)
    return current == {'status': 'ok', **evidence}


def write(request):
    kind = request['kind']
    target = request['target']
    uid = request['request_id']
    if request['op'] == 'receipt':
        if kind == 'reply' and request['reply'] and checkout(target):
            thread = request['thread']
            who = slack('auth.test')
            if who['team_id'] == thread['workspace'] and who['user_id'] == thread['sender']:
                rows = slack('conversations.replies', channel=thread['channel'], ts=thread['ts'], limit=15)['messages']
                if any(
                    row.get('client_msg_id') == uid
                    and row.get('user') == thread['sender']
                    and row.get('thread_ts') == thread['ts']
                    for row in rows
                ):
                    return {'status': 'received'}
            return {'status': 'unknown'}
        if kind != 'agent' or not request['agent_write'] or not checkout(target):
            return {'status': 'unknown'}
        receipt = json.loads(run('bdongle-agent', 'receipt', payload={'target': target, 'request_id': uid}))
    else:
        if (
            request['evidence'].get('incomplete')
            or not request['full']
            or not matches(read(request), request['evidence'])
        ):
            return {'status': 'changed'}
        text = request['text']
        if kind == 'reply':
            if not (request['reply'] and request['evidence'].get('linked') and len(text) <= 3000):
                return {'status': 'manual'}
            thread = request['thread']
            who = slack('auth.test')
            if not who.get('can_reply') or who['team_id'] != thread['workspace'] or who['user_id'] != thread['sender']:
                return {'status': 'changed'}
            result = slack(
                'chat.postMessage',
                channel=thread['channel'],
                thread_ts=thread['ts'],
                text=text.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;'),
                mrkdwn='false',
                parse='none',
                link_names='false',
                unfurl_links='false',
                unfurl_media='false',
                client_msg_id=uid,
                blocks=json.dumps([{'type': 'section', 'text': {'type': 'plain_text', 'text': text, 'emoji': False}}]),
            )
            if result.get('ts') and result.get('channel') == thread['channel']:
                return {'status': 'received'}
            return {'status': 'unknown'}
        if not (
            kind == 'agent'
            and request['agent_write']
            and request['evidence'].get('bound')
            and request['evidence'].get('state') == 'waiting'
        ):
            return {'status': 'manual'}
        receipt = json.loads(
            run(
                'bdongle-agent',
                'deliver',
                payload={
                    'target': target,
                    'text': text,
                    'request_id': uid,
                    'deadline': request['deadline'],
                    'kind': request['evidence']['operation'],
                    'protocol': 'bound-question-v1',
                },
            )
        )
    if receipt.get('request_id') == uid and receipt.get('status') in ('received', 'changed'):
        return {'status': receipt['status']}
    return {'status': 'unknown'}


def handle(request):
    if time.time() >= request['deadline']:
        return {'status': 'expired'}
    if request['op'] in ('read', 'deliver', 'receipt'):
        token = deadline.set(request['deadline'])
        try:
            return read(request) if request['op'] == 'read' else write(request)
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
