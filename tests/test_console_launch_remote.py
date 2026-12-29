"""A synthetic Herdr peer. No real sockets, workspaces or login profiles."""

import json
import os
import subprocess
import time
from pathlib import Path
from uuid import uuid4

import pytest

from brain_dongle.console import launch_remote as wire
from tests.test_console_bridge import LOGIN


@pytest.fixture
def fake(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    repo = tmp_path / 'code/catalog'
    repo.mkdir(parents=True)
    env = {'HOME': str(tmp_path), 'PATH': os.environ['PATH'], 'GIT_CONFIG_NOSYSTEM': '1'}
    subprocess.run(['git', 'init', '-q', '-b', 'topic'], cwd=repo, env=env, check=True)
    subprocess.run(
        [
            'git',
            '-c',
            'user.name=Demo',
            '-c',
            'user.email=demo@example.invalid',
            'commit',
            '-q',
            '--allow-empty',
            '-m',
            'demo',
        ],
        cwd=repo,
        env=env,
        check=True,
    )
    box = tmp_path / '.local/share/brain-dongle/console'
    box.mkdir(parents=True, mode=0o700)
    grant = box / 'grant.json'
    grant.write_text(json.dumps(LOGIN | {'expires': time.time() + 600, 'hashes': {}}))
    grant.chmod(0o600)
    calls = []
    snap: dict = {'protocol': 20, 'panes': [], 'tabs': [], 'agents': [], 'workspaces': []}

    def rpc(address, method, **args):
        if method == 'session.snapshot':
            return {'snapshot': snap}
        calls.append((method, args))
        assert not args.get('focus')
        if method == 'tab.rename':
            return {}
        if method == 'workspace.create':
            snap['workspaces'].append({'workspace_id': 'w1'})
        n = len(snap['tabs']) + 1
        tab = {'workspace_id': 'w1', 'tab_id': f'w1:t{n}'}
        pane = tab | {'pane_id': f'w1:p{n}', 'terminal_id': f'term_{n}', 'cwd': str(repo)}
        snap['tabs'].append(tab)
        snap['panes'].append(pane)
        return {'workspace': snap['workspaces'][0], 'tab': tab, 'root_pane': pane, 'layout': tab | {'root': pane}}

    monkeypatch.setattr(wire, '_rpc', rpc)
    monkeypatch.setattr(wire, '_session', lambda: ('fake', 'socket-1'))
    monkeypatch.setattr(wire, '_allowed', lambda request: box)
    monkeypatch.setattr(wire, '_tool', lambda name, root: '/usr/bin/' + name)
    plan = {
        'add_tabs': ['Work', 'Planner', 'Seshat', 'Watch'],
        'client': 'Claude',
        'workspace': None,
        'checkout': str(repo),
        'folder': None,
        'progress': False,
    }
    request = {
        'target': LOGIN,
        'deadline': time.time() + 500,
        'action': 'apply',
        'request_id': str(uuid4()),
        'plan': plan,
    }
    return request, calls, snap


def finish(request):
    for _ in range(8):
        result = wire.launch(request)
        if result['status'] != 'more':
            return result
    pytest.fail('layout did not converge')


def test_layout_reconciles_after_every_step(fake):
    request, calls, _snap = fake
    result = finish(request)
    assert result['status'] == 'ready' and result['workspace'] == 'w1' and result['pane'] == 'w1:p2'
    assert [method for method, _ in calls] == [
        'workspace.create',
        'tab.rename',
        'layout.apply',
        'tab.create',
        'layout.apply',
    ]
    assert calls[1][1]['label'] == 'Work'
    assert calls[2][1]['root']['command'][-2:] == ['Claude', 'plan']
    assert calls[2][1]['root']['env']['BDONGLE_LAUNCH_ID'] == request['request_id']
    assert calls[3][1]['label'] == 'Seshat' and calls[4][1]['tab_label'] == 'Watch'
    assert finish(request) == result and len(calls) == 5


def test_replaced_pane_stops_retry(fake):
    request, calls, snap = fake
    assert wire.launch(request)['status'] == 'more'
    snap['panes'][0]['terminal_id'] = 'replacement'
    assert finish(request)['status'] != 'ready'
    assert len(calls) == 1


def test_no_ambiguous_launch(fake):
    request, calls, snap = fake
    snap['panes'].append({'workspace_id': 'other', 'pane_id': 'w2:p1', 'cwd': request['plan']['checkout']})
    assert finish(request)['status'] != 'ready'
    assert not calls


def test_lookup_checks_direct_children(fake):
    request, calls, _ = fake
    lookup = request | {'action': 'lookup', 'project': 'catalog', 'folder': None}
    assert wire.launch(lookup) == {'status': 'ok', 'paths': [request['plan']['checkout']]}
    root = Path(request['plan']['checkout']).parent
    (root / 'catalog-copy').symlink_to(root / 'catalog')
    with pytest.raises(ValueError):
        wire.launch(lookup)
    with pytest.raises(ValueError):
        wire.launch(lookup | {'project': '../catalog'})
    assert not calls


def test_lost_creation_leaves_uncertain_workspace_alone(fake, monkeypatch):
    request, calls, snapshot = fake
    invoke = wire._rpc

    def lost(*args, **kwargs):
        result = invoke(*args, **kwargs)
        if args[1] == 'workspace.create':
            raise TimeoutError
        return result

    monkeypatch.setattr(wire, '_rpc', lost)
    with pytest.raises(TimeoutError):
        wire.launch(request)
    monkeypatch.setattr(wire, '_rpc', invoke)
    assert wire.launch(request)['status'] == 'partial'
    assert len(calls) == 1
    for key in ('workspaces', 'tabs', 'panes'):
        snapshot[key].clear()
    assert finish(request)['status'] == 'ready'


def test_install_scope_rechecked(tmp_path, monkeypatch):
    from brain_dongle.console import install

    monkeypatch.setenv('HOME', str(tmp_path))
    target = LOGIN | {'user': wire.pwd.getpwuid(os.getuid()).pw_name}
    request = {
        'target': target,
        'deadline': time.time() + 500,
        'op': 'install',
        'questions': False,
        'updates': False,
        'sources': {'bridge.py': '# synthetic', 'client.py': '# fake'},
    }
    assert install.handle(request)['status'] == 'ok'
    request['hashes'] = install._hashes({k: v.encode() for k, v in request['sources'].items()})
    folder = wire._allowed(request)
    with pytest.raises(ValueError):
        wire._allowed(request | {'target': target | {'company': 'alt'}})
    with pytest.raises(ValueError):
        wire._allowed(request | {'deadline': time.time() - 3})
    (folder / 'client.py').write_text('edited')
    with pytest.raises(ValueError):
        wire._allowed(request)


def test_unsafe_checkout_stays_on_box(fake):
    request, calls, _ = fake
    repo = Path(request['plan']['checkout'])
    repo.rename(repo.with_name('ghp_' + 'x' * 24 + '-catalog'))
    with pytest.raises(ValueError):
        wire.launch(request | {'action': 'lookup', 'project': 'catalog', 'folder': None})
    assert not calls


def test_unsafe_branch_stops_launch_before_mutation(fake):
    request, calls, _ = fake
    repo = Path(request['plan']['checkout'])
    wire._git(repo, 'branch', '-m', 'ghp_' + 'x' * 24)
    assert wire.launch(request) == {'status': 'changed'}
    assert not calls
