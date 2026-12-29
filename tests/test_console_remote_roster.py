"""Drive the SSH helper with synthetic Herdr, Git and Seshat output."""

import json
import subprocess
from types import SimpleNamespace

import pytest

from brain_dongle.console import remote

SESSION = '496a4cdc-69e1-4893-91ac-b685e27e0181'
REQUEST = {'op': 'roster', 'target': {'user': 'worker'}, 'deadline': 4102444800}


@pytest.fixture
def snapshot(monkeypatch):
    agent = {
        'workspace_id': 'w1',
        'tab_id': 'w1:t1',
        'pane_id': 'w1:p1',
        'agent': 'Codex',
        'agent_status': 'blocked',
        'agent_session': {'kind': 'id', 'source': 'client', 'agent': 'Codex', 'value': SESSION},
        'terminal_title': 'private',
        'title': 'private',
        'tokens': {'value': 'private'},
    }
    snap = {
        'protocol': 1,
        'agents': [agent],
        'workspaces': [{'workspace_id': 'w1', 'label': 'private'}, {'workspace_id': 'w2'}],
        'tabs': [
            {'workspace_id': 'w1', 'tab_id': 'w1:t2', 'label': 'Watch'},
            {'workspace_id': 'w1', 'tab_id': 'w1:t1', 'label': 'Plan'},
        ],
        'panes': [agent, {'workspace_id': 'w1', 'tab_id': 'w1:t2', 'pane_id': 'w1:p2'}],
    }
    monkeypatch.setattr(remote.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name='worker'))
    monkeypatch.setattr(remote.shutil, 'which', lambda name: '/usr/bin/' + name)

    def run(*argv, **kwargs):
        assert argv == ('herdr', 'api', 'snapshot')
        return json.dumps({'result': {'type': 'session_snapshot', 'snapshot': snap}})

    monkeypatch.setattr(remote, 'run', run)
    return snap


def test_layout_is_read_only(snapshot):
    data = remote.handle(REQUEST)
    assert data['status'] == 'ok'
    assert data['agents'][0]['state'] == 'waiting'
    assert data['agents'][0]['session'] == SESSION
    assert len(data['agents']) == 1
    assert [t['tab_id'] for t in data['tabs']] == ['w1:t2', 'w1:t1']
    assert len(data['panes']) == len(data['workspaces']) == 2
    assert 'private' not in json.dumps(data)
    assert 'Watch' not in json.dumps(data)
    assert remote.handle(REQUEST | {'labels': True})['tabs'][0]['label'] == 'Watch'


def test_login_before_commands(snapshot, monkeypatch):
    monkeypatch.setattr(remote, 'run', lambda *args, **kwargs: pytest.fail('ran a command'))
    assert remote.handle(REQUEST | {'target': {'user': 'other'}})['status'] == 'changed'


def test_no_socket_is_not_empty(snapshot, monkeypatch):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args, stderr='private')

    monkeypatch.setattr(remote, 'run', fail)
    assert remote.handle(REQUEST) == {'status': 'unknown', 'reason': 'socket'}
    monkeypatch.setattr(remote.shutil, 'which', lambda name: None)
    assert remote.handle(REQUEST) == {'status': 'unknown', 'reason': 'herdr_missing'}


@pytest.mark.parametrize(
    'key,value', [('protocol', 2), ('agents', None), ('tabs', []), ('panes', []), ('workspaces', [{}])]
)
def test_reject_invalid_layout(snapshot, key, value):
    snapshot[key] = value
    assert remote.handle(REQUEST) == {'status': 'unknown', 'reason': 'invalid'}


@pytest.mark.parametrize(
    'change', [{'kind': 'path'}, {'agent': 'Claude'}, {'value': '/private'}, {'source': 'unverified'}]
)
def test_invalid_references_are_visible_only(snapshot, change):
    snapshot['agents'][0]['agent_session'].update(change)
    result = remote.handle(REQUEST)
    assert 'session' not in result['agents'][0]
    assert 'private' not in json.dumps(result)


def test_follow_moves_but_reject_replacements_and_duplicates(snapshot):
    selection = {'herdr_session': 'default', 'agent': 'Codex', 'session': SESSION, 'pane_id': 'w1:p19'}
    req = REQUEST | {'op': 'locate', 'selection': selection}
    assert remote.handle(req)['location']['pane_id'] == 'w1:p1'
    first = snapshot['agents'][0]
    second = first | {'pane_id': 'w1:p2', 'tab_id': 'w1:t2'}
    snapshot['agents'].append(second)
    snapshot['panes'][1] = second
    assert remote.handle(req)['status'] == 'changed'
    snapshot['agents'].pop()
    snapshot['panes'].pop()
    first['agent_session']['value'] = '496a4cdc-69e1-4893-91ac-b685e27e0182'
    assert remote.handle(req)['status'] == 'changed'


def test_filter_again_on_receipt(snapshot):
    data = remote.handle(REQUEST | {'labels': True})
    data['agents'][0].update(can_assign=True, raw='private')
    assert 'private' not in json.dumps(remote.clean_roster(data))
    assert 'can_assign' not in remote.clean_roster(data)['agents'][0]
    data['agents'][0]['pane_id'] = 'bad\x1b[2J'
    assert remote.clean_roster(data)['status'] == 'unknown'


def test_named_session(snapshot, monkeypatch):
    original = remote.run

    def named(*argv, **kwargs):
        assert argv == ('herdr', '--session', 'demo', 'api', 'snapshot')
        return original('herdr', 'api', 'snapshot')

    monkeypatch.setattr(remote, 'run', named)
    assert remote.handle(REQUEST | {'herdr_session': 'demo'})['agents'][0]['herdr_session'] == 'demo'
    assert remote.handle(REQUEST | {'herdr_session': '--other'})['status'] == 'unknown'


def test_progress_once_for_two_worktrees(snapshot, tmp_path, monkeypatch):
    common = tmp_path / 'main' / '.git'
    (common / 'seshat').mkdir(parents=True)
    (common / 'seshat' / 'tasks.sqlite3').touch()
    (tmp_path / 'topic').mkdir()
    for pane, name in zip(snapshot['panes'], ['main', 'topic'], strict=True):
        pane['cwd'] = str(tmp_path / name)
    calls = []
    original = remote.run

    def read(*argv, **kwargs):
        if argv[0] == 'herdr':
            return original(*argv)
        if argv[0] == 'git':
            return {
                ('rev-parse', '--show-toplevel'): argv[2],
                ('rev-parse', 'HEAD'): 'a' * 40,
                ('branch', '--show-current'): 'demo',
                ('rev-parse', '--path-format=absolute', '--git-common-dir'): str(common),
            }[argv[3:]]
        assert argv == ('/usr/bin/seshat', 'progress', '--json')
        calls.append(kwargs['cwd'])
        return json.dumps(
            {
                'features': [
                    {
                        'tasks': [
                            {'stage': 'done'},
                            {'stage': 'in_review', 'update': {'at': '2026-01-01T12:00:00Z', 'message': 'Checking'}},
                        ]
                    }
                ],
                'attention': [{'kind': 'decision', 'request': 'private'}],
            }
        )

    monkeypatch.setattr(remote, 'run', read)
    assert remote.handle(REQUEST)['agents'][0]['head'] == 'a' * 40
    assert not calls
    data = remote.handle(REQUEST | {'progress': True})
    assert len(calls) == 1
    for row in data['panes']:
        assert row['progress'] == {'status': 'ok', 'total': 2, 'integrated': 1, 'reviews': 1, 'decisions': 1}
    assert 'private' not in json.dumps(data)
    assert remote.handle(REQUEST | {'progress': True, 'updates': True})['panes'][1]['progress']['update'] == 'Checking'
    monkeypatch.setattr(remote.shutil, 'which', lambda name: None if name == 'seshat' else name)
    assert remote.handle(REQUEST | {'progress': True})['panes'][0]['progress'] == {'status': 'unavailable'}


@pytest.mark.parametrize('change', [{'agent': 'Claude'}, {'agent_session': None}, {'terminal_id': 'term-2'}])
def test_conflicting_pane_cannot_verify_a_selection(snapshot, change):
    snapshot['agents'][0]['terminal_id'] = 'term-1'
    snapshot['panes'][0] = snapshot['agents'][0] | change
    selection = {'herdr_session': 'default', 'agent': 'Codex', 'session': SESSION}
    assert remote.handle(REQUEST | {'op': 'locate', 'selection': selection})['status'] != 'ok'


def test_progress_invocation_excludes_checkout_tools(monkeypatch, tmp_path):
    monkeypatch.setenv('PYTHONPATH', str(tmp_path))
    monkeypatch.setenv('GIT_DIR', '/other')
    monkeypatch.setenv('PATH', f'{tmp_path}/tools:.:/usr/bin')

    def child(argv, **kwargs):
        assert kwargs['env']['PATH'] == '/usr/bin'
        assert 'PYTHONPATH' not in kwargs['env'] and 'GIT_DIR' not in kwargs['env']
        assert kwargs['env']['GIT_CONFIG_KEY_1'] == 'core.fsmonitor'
        return SimpleNamespace(stdout='{}')

    monkeypatch.setattr(subprocess, 'run', child)
    remote.run('/usr/bin/seshat', 'progress', '--json', cwd=str(tmp_path))


def test_expired_during_snapshot(snapshot, monkeypatch):
    clock = iter([1, 3])
    monkeypatch.setattr(remote.time, 'time', lambda: next(clock))
    assert remote.handle(REQUEST | {'deadline': 2}) == {'status': 'expired', 'reason': 'expired'}


@pytest.mark.parametrize('protocol', [1, 20])
def test_supported_protocols(snapshot, protocol):
    snapshot['protocol'] = protocol
    assert remote.handle(REQUEST)['agents'][0]['session'] == SESSION


def test_skip_empty_agent_slot(snapshot):
    snapshot['agents'].append({'pane_id': 'w1:p2'})
    assert [row['agent'] for row in remote.handle(REQUEST)['agents']] == ['Codex']


def test_boolean_is_not_a_protocol_version(snapshot):
    snapshot['protocol'] = True
    assert remote.handle(REQUEST) == {'status': 'unknown', 'reason': 'invalid'}


def test_roster_filters_credentials_even_with_full_permissions(snapshot):
    secret = 'Bearer synthetic-example'
    data = remote.handle(REQUEST)
    data['workspaces'][0]['label'] = secret
    data['tabs'][0]['label'] = secret
    data['tabs'][1]['label'] = 'Plan'
    data['panes'][0]['progress'] = {
        'status': 'ok',
        'total': 2,
        'integrated': 1,
        'reviews': 1,
        'decisions': 0,
        'update': secret,
    }
    data['agents'][0]['worktree'] = '/demo/' + secret
    clean = remote.clean_roster(data, labels=True, updates=True, progress=True)
    assert clean['tabs'][1]['label'] == 'Plan'
    assert clean['panes'][0]['progress']['integrated'] == 1
    assert secret not in json.dumps(clean)


def test_standalone_credential_filters_stay_in_sync():
    from brain_dongle import training_sets
    from brain_dongle.console import bridge, launch_remote

    for helper in (bridge, remote, launch_remote):
        assert helper._CREDENTIAL.pattern == training_sets._CREDENTIAL.pattern
        assert helper._CREDENTIAL.flags == training_sets._CREDENTIAL.flags
