import json
from types import SimpleNamespace

import pytest

from brain_dongle.console import remote
from brain_dongle.console.ssh import SSHBox
from tests.test_console import TARGET, THREAD

PIN = 'ssh-ed25519 ' + 'A' * 68
BOX = TARGET | {'user': 'worker', 'host_id': PIN}
WATCH = {
    'target': BOX,
    'thread': THREAD | {'sender': 'U1'},
    'reads': ['check', 'thread', 'question'],
    'policy': {'display': 'status', 'retain': 'status'},
}


def test_fixed_wire(monkeypatch):
    def run(argv, **opts):
        assert BOX['worktree'] not in ' '.join(argv)
        assert 'StrictHostKeyChecking=yes' in argv
        request = json.loads(opts['input'])
        assert request['op'] == 'read' and not request['full']
        assert 'personal' not in request
        return SimpleNamespace(stdout='{"status":"ok"}')

    monkeypatch.setattr('subprocess.run', run)
    assert SSHBox().read(WATCH | {'personal': {'user': 'secret'}}) == {'status': 'ok'}


@pytest.mark.parametrize(
    ('field', 'value'), [('host', '-oProxyCommand=x'), ('remote', 'a/../b'), ('host_id', 'key'), ('user', '-x')]
)
def test_invalid_pins_never_launch(monkeypatch, field, value):
    monkeypatch.setattr('subprocess.run', lambda *a, **kw: pytest.fail('launched'))
    with pytest.raises(ValueError):
        SSHBox().read(WATCH | {'target': BOX | {field: value}})


def test_ambiguous_herdr():
    row = {'session_id': 'agent', 'cwd': '/demo/test', 'status': 'waiting', 'pane_id': 'p1', 'task': 'private'}
    assert remote.herdr(BOX, [row, row]) == {'state': 'ambiguous'}
    assert remote.herdr(BOX, [row | {'cwd': '/other'}]) == {'state': 'missing'}
    assert remote.herdr(BOX, [row]) == {'state': 'waiting'}


def test_thread(monkeypatch):
    data = {'messages': [{'ts': '123.456', 'text': 'PR #42 private'}]}
    monkeypatch.setattr(remote, 'slack', lambda *a, **kw: data)
    assert remote.thread_fact(THREAD, False) == {'linked': False}
    data['messages'][0]['text'] = 'https://github.com/demo/test/pull/420'
    assert not remote.thread_fact(THREAD, False)['linked']
    data['messages'][0]['text'] = 'https://github.com/demo/test/pull/42 private'
    assert remote.thread_fact(THREAD, False) == {'linked': True}
    assert 'private' in remote.thread_fact(THREAD, True)['message']


def test_github_only(monkeypatch):
    monkeypatch.setattr(remote, 'checkout', lambda target: True)
    repo = {'full_name': BOX['remote']}
    head = {'repo': repo, 'ref': BOX['branch'], 'sha': BOX['head']}
    pr = {'number': 42, 'head': head, 'base': {'repo': repo}, 'merged': False, 'title': 'secret'}
    runs = {'total_count': 1, 'check_runs': [{'conclusion': 'failure', 'name': 'secret'}]}
    monkeypatch.setattr(remote, 'github', lambda path: pr if '/pulls/' in path else runs)
    request = WATCH | {'reads': ['check'], 'full': False}
    assert remote.read(request) == {'status': 'ok', 'check': 'failed', 'merged': False, 'deployment': 'unknown'}
    head['sha'] = 'b' * 40
    assert remote.read(request) == {'status': 'changed'}


def test_wrong_workspace(monkeypatch):
    monkeypatch.setattr(remote, 'checkout', lambda target: True)

    def auth(method):
        assert method == 'auth.test'
        return {'team_id': 'different', 'user_id': 'U1'}

    monkeypatch.setattr(remote, 'slack', auth)
    assert remote.read(WATCH | {'reads': ['thread']}) == {'status': 'changed'}


def test_expiry_during_checkout(monkeypatch):
    clock = [1]
    monkeypatch.setattr(remote.time, 'time', lambda: clock[0])

    def checkout(target):
        clock[0] = 3
        return True

    monkeypatch.setattr(remote, 'checkout', checkout)
    monkeypatch.setattr('subprocess.run', lambda *a, **kw: pytest.fail('unexpected read'))
    with pytest.raises(TimeoutError):
        remote.handle(WATCH | {'op': 'read', 'deadline': 2})
