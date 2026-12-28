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
    row = {
        'agent_session': {'agent': 'Claude', 'kind': 'id', 'value': 'agent', 'source': 'client'},
        'agent': 'Claude',
        'cwd': '/demo/test',
        'agent_status': 'blocked',
        'pane_id': 'p1',
        'terminal_id': 't1',
        'terminal_title': 'private',
        'revision': 1,
    }
    assert remote.herdr(BOX, [row | {'agent_session': None}]) == {'state': 'missing'}
    assert remote.herdr(BOX, [row | {'foreground_cwd': '/other'}]) == {'state': 'missing'}
    assert remote.herdr(BOX, [row | {'agent': 'Codex'}]) == {'state': 'missing'}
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


def test_kind_at_receiver(monkeypatch):
    monkeypatch.setattr('shutil.which', lambda name: name == 'bdongle-agent')
    answer = {'protocol': 'bound-question-v1', 'target': BOX, 'kind': 'answer', 'state': 'waiting'}

    def client(*argv, payload):
        if 'deliver' in argv:
            assert payload['kind'] == 'answer'
            return json.dumps({'status': 'received', 'request_id': 'one'})
        return json.dumps(answer)

    monkeypatch.setattr(remote, 'run', client)
    monkeypatch.setattr(remote, 'checkout', lambda target: True)
    req = WATCH | {
        'reads': ['question'],
        'full': True,
        'op': 'deliver',
        'text': 'yes',
        'kind': 'agent',
        'deadline': 1e12,
        'request_id': 'one',
        'agent_write': True,
    }
    evidence = remote.agent(req)
    assert evidence['operation'] == 'answer'
    req['evidence'] = evidence
    assert remote.handle(req) == {'status': 'received'}
    answer['kind'] = 'instruction'
    assert remote.handle(req) == {'status': 'changed'}


@pytest.mark.parametrize(
    ('facts', 'evidence'),
    [
        ({'state': 'missing', 'linked': True}, {'state': 'missing', 'bound': False, 'linked': True}),
        ({'linked': False, 'message': 'not included', 'message_ts': '12'}, {'linked': False}),
    ],
)
def test_compare_only_matching_facts(monkeypatch, facts, evidence):
    monkeypatch.setattr(SSHBox, 'read', lambda self, item: {'status': 'ok', **facts})
    assert SSHBox().verify(WATCH | {'evidence': evidence})


def test_herdr_unavailable_does_not_hide_git(monkeypatch):
    monkeypatch.setattr('shutil.which', lambda name: name == 'herdr')

    def fail(*a):
        raise OSError

    monkeypatch.setattr(remote, 'run', fail)
    assert remote.agent(WATCH | {'full': False}) == {'state': 'unknown'}


@pytest.mark.parametrize('suffix', ['one', 'two'])
def test_incomplete_question_blocks_approval(monkeypatch, suffix):
    monkeypatch.setattr('shutil.which', lambda name: name == 'bdongle-agent')
    answer = {
        'protocol': 'bound-question-v1',
        'target': BOX,
        'kind': 'answer',
        'state': 'waiting',
        'question_text': 'a' * 2000 + suffix,
    }
    monkeypatch.setattr(remote, 'run', lambda *args, **kwargs: json.dumps(answer))
    facts = remote.agent(WATCH | {'full': True})
    assert facts['incomplete'] and not facts.get('bound')
    assert not facts.get('question_text')


def test_overlong_thread(monkeypatch):
    data = {'messages': [{'ts': '123.456', 'text': 'https://github.com/demo/test/pull/42 ' + 'x' * 2000}]}
    monkeypatch.setattr(remote, 'slack', lambda *a, **kw: data)
    facts = remote.thread_fact(THREAD, True)
    assert facts['incomplete'] and not facts.get('message')


@pytest.mark.parametrize('program', ['git', 'gh', 'herdr', 'bdongle-agent'])
def test_child_secrets(monkeypatch, program):
    for key in ('BDONGLE_COMPANY_SLACK_TOKEN', 'GH_TOKEN', 'GITHUB_TOKEN'):
        monkeypatch.setenv(key, 'synthetic')

    def call(argv, **kwargs):
        env = kwargs['env']
        assert 'BDONGLE_COMPANY_SLACK_TOKEN' not in env
        assert ('GH_TOKEN' in env) == (program == 'gh')
        assert ('GITHUB_TOKEN' in env) == (program == 'gh')
        return SimpleNamespace(stdout='ok')

    monkeypatch.setattr('subprocess.run', call)
    assert remote.run(program) == 'ok'


def test_owner_link_and_teammate_reply(monkeypatch):
    rows = [
        {'user': 'U1', 'ts': '123.456', 'text': 'https://github.com/demo/test/pull/42'},
        {'user': 'U2', 'ts': '123.457', 'text': 'Merged?'},
        {'user': 'U1', 'ts': '123.458', 'text': 'Checking.'},
    ]
    monkeypatch.setattr(remote, 'slack', lambda *a, **kw: {'messages': rows})
    assert remote.thread_fact(WATCH['thread'], True) == {'linked': True, 'message': 'Merged?', 'message_ts': '123.457'}
