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


def run(*argv, payload=None, cwd=None):
    fresh()
    env = os.environ.copy()
    env.pop('BDONGLE_COMPANY_SLACK_TOKEN', None)
    if argv[0] != 'gh':
        for key in ('GH_TOKEN', 'GITHUB_TOKEN', 'GH_ENTERPRISE_TOKEN', 'GITHUB_ENTERPRISE_TOKEN'):
            env.pop(key, None)
    if cwd is not None:
        # Never search the checkout for Python imports, tools or Git hooks.
        env = {k: v for k, v in env.items() if not k.startswith(('PYTHON', 'GIT_'))}
        env['PATH'] = os.pathsep.join(
            p for p in os.get_exec_path(env) if os.path.isabs(p) and not Path(p).resolve().is_relative_to(cwd)
        )
        env.update(
            PYTHONSAFEPATH='1',
            GIT_CONFIG_COUNT='2',
            GIT_CONFIG_KEY_0='core.hooksPath',
            GIT_CONFIG_VALUE_0='/dev/null',
            GIT_CONFIG_KEY_1='core.fsmonitor',
            GIT_CONFIG_VALUE_1='false',
        )
    return subprocess.run(
        argv,
        env=env,
        cwd=cwd,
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


_READ_ERRORS = (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, AttributeError, RecursionError)
# Match the recognizable credentials filtered by training_sets. This file runs alone on the box.
_CREDENTIAL = re.compile(
    r'\bbearer\s+[^\s"\x27,;]{6,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
    r'|\b(?:gh[pousr]_|github_pat_|xox[baprs]-|sk-(?:proj-)?)[A-Za-z0-9_-]{12,}'
    r'|\b(?:password|api[_ -]?key|access[_ -]?token|client[_ -]?secret|secret)'
    r'\s*[:=]\s*["\x27]?[^\s"\x27,;]{8,}'
    r'|[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/@]+@',
    re.IGNORECASE,
)
_SESSION = r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}'
_UUID = r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}'
_REASONS = ('herdr_missing', 'socket', 'invalid', 'login', 'expired', 'selection')
_INVALID = {'status': 'unknown', 'reason': 'invalid'}


def _text(value, limit):
    return isinstance(value, str) and 0 < len(value) <= limit and value.isprintable() and not _CREDENTIAL.search(value)


def _rows(rows):
    if not isinstance(rows, list) or len(rows) > 1024 or any(not isinstance(row, dict) for row in rows):
        raise ValueError('invalid snapshot rows')
    return rows


def _location(row, field):
    value = row[field]
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9:_-]{0,95}', value):
        raise ValueError('invalid location')
    return value


def _git_fields(row):
    result = {}
    root = row.get('worktree')
    if _text(root, 1024) and root.startswith('/') and '..' not in Path(root).parts:
        result['worktree'] = root
        if _text(row.get('branch'), 255):
            result['branch'] = row['branch']
        if re.fullmatch(r'[0-9a-f]{40}(?:[0-9a-f]{24})?', row.get('head', '')):
            result['head'] = row['head']
    return result


def _clean_progress(row, updates):
    if row['status'] != 'ok':
        return {'status': 'unavailable'}
    counts = {key: row[key] for key in ('total', 'integrated', 'reviews', 'decisions')}
    if (
        any(type(n) is not int or not 0 <= n <= 1000000 for n in counts.values())
        or counts['integrated'] > counts['total']
    ):
        raise ValueError('invalid progress')
    if updates and _text(row.get('update'), 500):
        counts['update'] = row['update']
    return {'status': 'ok', **counts}


def clean_roster(result, *, labels=False, progress=False, updates=False):
    """Project an untrusted reply onto the approved fields at both ends."""
    try:
        if result['status'] != 'ok':
            if result['status'] in ('unknown', 'changed', 'expired') and result.get('reason') in _REASONS:
                return {'status': result['status'], 'reason': result['reason']}
            return _INVALID.copy()
        output: dict = {'status': 'ok'}
        # The shared service also accepts a list of agents without a layout.
        layout = any(key in result for key in ('workspaces', 'tabs', 'panes'))
        fields = ('workspace_id', 'tab_id', 'pane_id')
        parents = set()
        for group, depth in (('workspaces', 1), ('tabs', 2), ('panes', 3), ('agents', 3)):
            if not layout and group != 'agents':
                continue
            output[group] = []
            locations = set()
            seen = set()
            for row in _rows(result[group]):
                item = {field: _location(row, field) for field in fields[:depth]}
                location = tuple(item.values())
                parent = location if group == 'agents' else location[:-1]
                if location[-1] in seen or (layout and parent and parent not in parents):
                    raise ValueError('inconsistent snapshot')
                seen.add(location[-1])
                locations.add(location)
                if group in ('workspaces', 'tabs'):
                    if labels and _text(row.get('label'), 120):
                        item['label'] = row['label']
                else:
                    item.update(_git_fields(row))
                    if group == 'panes' and progress and 'progress' in row:
                        item['progress'] = _clean_progress(row['progress'], updates)
                if group == 'agents':
                    name = row.get('herdr_session', 'default')
                    if (
                        not re.fullmatch(_SESSION, name)
                        or row['agent'] not in ('Codex', 'Claude')
                        or row['state'] not in ('waiting', 'working', 'idle', 'done', 'unknown')
                    ):
                        raise ValueError('invalid agent')
                    item.update(herdr_session=name, agent=row['agent'], state=row['state'])
                    if re.fullmatch(_UUID, row.get('session', '')):
                        item['session'] = row['session']
                output[group].append(item)
            parents = locations
        if len(json.dumps(output)) > 1024 * 1024:
            raise ValueError('roster too large')
        return output
    except _READ_ERRORS:
        return _INVALID.copy()


def _progress(root, cache):
    unavailable = {'status': 'unavailable'}
    try:
        common = Path(run('git', '-C', root, 'rev-parse', '--path-format=absolute', '--git-common-dir')).resolve(
            strict=True
        )
        if common not in cache:
            cache[common] = unavailable
            tool = shutil.which('seshat')
            if not tool or not Path(tool).is_absolute() or Path(tool).resolve().is_relative_to(root):
                return unavailable
            db = common / 'seshat' / 'tasks.sqlite3'
            if db.resolve() != db or not db.is_file():
                return unavailable
            data = json.loads(run(tool, 'progress', '--json', cwd=root))
            tasks = [t for feature in data['features'] for t in feature['tasks']]
            attention = data['attention']
            summary = {
                'status': 'ok',
                'total': len(tasks),
                'integrated': sum(t['stage'] == 'done' for t in tasks),
                'reviews': sum(t['stage'] == 'in_review' for t in tasks) + sum(a['kind'] == 'pr' for a in attention),
                'decisions': sum(a['kind'] == 'decision' for a in attention),
            }
            latest = max((t['update'] for t in tasks if t.get('update')), key=lambda u: u['at'], default=None)
            if latest:
                summary['update'] = latest['message']
            cache[common] = summary
        return cache[common]
    except _READ_ERRORS:
        return unavailable


def _checkout_facts(folder):
    if not _text(folder, 1024) or not folder.startswith('/') or not shutil.which('git'):
        return {}
    argv = ('git', '-C', folder)
    result = {}
    try:
        root = run(*argv, 'rev-parse', '--show-toplevel')
        if not _text(root, 1024) or not root.startswith('/') or not Path(folder).resolve().is_relative_to(root):
            return {}
        result['worktree'] = root
        result['branch'] = run(*argv, 'branch', '--show-current')
        result['head'] = run(*argv, 'rev-parse', 'HEAD')
    except _READ_ERRORS:
        pass
    return _git_fields(result)


def _snapshot(request):
    name = request.get('herdr_session', 'default')
    if not re.fullmatch(_SESSION, name):
        return _INVALID.copy()
    args = [] if name == 'default' else ['--session', name]
    raw = run('herdr', *args, 'api', 'snapshot')
    if len(raw) > 8 * 1024 * 1024:
        return _INVALID.copy()
    result = json.loads(raw)['result']
    snap = result['snapshot']
    protocol = snap['protocol']
    if result['type'] != 'session_snapshot' or type(protocol) is not int or protocol not in (1, 20):
        return _INVALID.copy()
    panes = _rows(snap['panes'])
    agents = []
    by_pane = {}
    for row in _rows(snap['agents']):
        kind = row.get('agent')
        if kind not in ('Claude', 'Codex'):
            continue
        ref = row.get('agent_session') or {}
        state = row.get('agent_status', 'unknown')
        info = {k: row[k] for k in ('workspace_id', 'tab_id', 'pane_id', 'agent')}
        info.update(herdr_session=name, state='waiting' if state == 'blocked' else state)
        if ref.get('kind') == 'id' and ref.get('source') == 'client' and ref.get('agent') == kind:
            info['session'] = ref['value']
        agents.append(info)
        by_pane[row['pane_id']] = row

    for pane in panes:
        agent = by_pane.get(pane['pane_id'])
        if agent is not None and any(
            field in pane and field in agent and pane[field] != agent[field]
            for field in ('agent', 'agent_session', 'terminal_id')
        ):
            return _INVALID.copy()

    data = {'status': 'ok', 'workspaces': snap['workspaces'], 'tabs': snap['tabs'], 'agents': agents}
    filters = {key: request.get(key) is True for key in ('labels', 'progress', 'updates')}
    # Never trust Git facts or progress reported by the terminal itself.
    data['panes'] = [{key: p[key] for key in ('workspace_id', 'tab_id', 'pane_id')} for p in panes]
    output = clean_roster(data, labels=filters['labels'])
    if output['status'] != 'ok':
        return output
    if request['op'] == 'locate':
        selected = request['selection']
        matches = [
            a
            for a in output['agents']
            if a.get('session') and all(a[k] == selected[k] for k in ('agent', 'session', 'herdr_session'))
        ]
        if len(matches) != 1:
            return {'status': 'changed', 'reason': 'selection'}
        return {'status': 'ok', 'location': matches[0]}

    folders = {}
    clones = {}
    facts = {}
    for raw_pane, pane in zip(panes, output['panes'], strict=True):
        key = pane['pane_id']
        agent = by_pane.get(key, {})
        folder = (
            agent.get('foreground_cwd') or raw_pane.get('foreground_cwd') or raw_pane.get('cwd') or agent.get('cwd')
        )
        if folder not in folders:
            folders[folder] = _checkout_facts(folder)
        facts[key] = folders[folder]
        pane.update(facts[key])
        if filters['progress'] and 'worktree' in pane:
            pane['progress'] = _progress(pane['worktree'], clones)
    for row in output['agents']:
        row.update(facts[row['pane_id']])
    return clean_roster(output, **filters)


def roster(request):
    if pwd.getpwuid(os.getuid()).pw_name != request['target']['user']:
        return {'status': 'changed', 'reason': 'login'}
    if not shutil.which('herdr'):
        return {'status': 'unknown', 'reason': 'herdr_missing'}
    try:
        output = _snapshot(request)
    except (OSError, subprocess.SubprocessError):
        output = {'status': 'unknown', 'reason': 'socket'}
    except _READ_ERRORS:
        output = _INVALID.copy()
    if time.time() >= request['deadline']:
        return {'status': 'expired', 'reason': 'expired'}
    return output


def handle(request):
    if time.time() >= request['deadline']:
        return {'status': 'expired'}
    if request['op'] in ('read', 'deliver', 'receipt', 'roster', 'locate'):
        token = deadline.set(request['deadline'])
        try:
            if request['op'] in ('roster', 'locate'):
                return roster(request)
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
