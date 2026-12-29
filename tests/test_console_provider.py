"""Only synthetic GitHub objects and an in-memory company client."""

import pytest


def test_provider_rejects_unknown_login_before_any_commands():
    from brain_dongle.console import provider

    assert (
        provider.provider_request({'target': {'user': 'invalid user'}, 'deadline': 4102444800}, None)['status']
        == 'changed'
    )


@pytest.mark.parametrize(
    'origin',
    [
        'git@other.invalid:org/name',
        'https://github.com/org/..',
        'https://github.com/org/repo?token=123',
        'https://user@github.com/org/repo',
        'ssh://git@github.com/org/test/extra',
    ],
)
def test_unsupported_origin(origin):
    from brain_dongle.console import provider

    with pytest.raises(ValueError):
        provider.repository(origin)


@pytest.fixture
def helper(tmp_path, monkeypatch):
    import subprocess
    import time
    from types import SimpleNamespace
    from uuid import uuid4

    from brain_dongle.console import provider
    from tests.test_console_connected import CLIENT
    from tests.test_console_roster import TARGET

    monkeypatch.setattr(provider.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name=TARGET['user']))
    root = tmp_path / 'repo'
    root.mkdir()

    def git(*args):
        return subprocess.run(
            ['git', '-C', str(root), *args], check=True, text=True, stdout=subprocess.PIPE
        ).stdout.strip()

    monkeypatch.setenv('GIT_CONFIG_GLOBAL', '/dev/null')
    monkeypatch.setenv('GIT_CONFIG_NOSYSTEM', '1')
    git('init', '-q', '-b', 'main')
    git('remote', 'add', 'origin', 'git@github.com:Acme/Payments.git')
    git(
        '-c',
        'core.hooksPath=/dev/null',
        '-c',
        'user.email=demo@example.invalid',
        '-c',
        'user.name=Example',
        'commit',
        '--allow-empty',
        '-qm',
        'Sample',
    )
    target = (
        TARGET | CLIENT | {'mode': 'plan', 'worktree': str(root), 'branch': 'main', 'head': git('rev-parse', 'HEAD')}
    )
    calls = []
    meta = {'id': 23, 'full_name': 'Acme/Payments'}
    pull = {
        'number': 42,
        'id': 33,
        'state': 'open',
        'draft': False,
        'head': {'sha': 'a' * 40, 'repo': meta},
        'base': {'repo': meta},
    }
    reviews = []
    data = {'login': 'acme-dev', 'diff': 'diff --git a/a b/a\n+synthetic private change\n', 'pull': pull}

    class Fake:
        def __init__(self, request, repo):
            assert repo == 'acme/payments'

        def api(self, path, *, payload=None, diff=False):
            calls.append((path, payload))
            if diff:
                return data['diff']
            if payload:
                assert path == '/pulls/42/reviews'
                reply = {
                    'id': 90,
                    'user': {'login': data['login']},
                    'body': payload['body'],
                    'commit_id': payload['commit_id'],
                    'state': 'COMMENTED',
                    'pull_request_url': 'https://api.github.com/repos/Acme/Payments/pulls/42',
                    'submitted_at': '2026-12-01T00:00:00Z',
                }
                reviews.append(reply)
                return reply
            return {
                '/user': {'login': data['login']},
                '': meta,
                '/pulls/42': pull,
                '/pulls?state=open&per_page=100': [pull],
                '/pulls/42/reviews?per_page=100': reviews,
                '/issues/42/comments?per_page=100': [{'id': 13, 'user': {'login': 'other'}}],
                '/pulls/42/comments?per_page=100': [{'id': 20, 'user': {'login': 'ACME-DEV'}}],
            }[path]

    monkeypatch.setattr(provider, 'GitHub', Fake)
    sent = []

    def client(req):
        if req['op'] == 'clients':
            return {'status': 'ok', 'clients': [target]}
        sent.append(req)
        return {'status': 'received'}

    request = {'deadline': time.time() + 60, 'target': target, 'action': 'preview', 'hashes': {}}
    source = provider.provider_request(request, client)['source']
    request.update(source=source, pr=42, head='a' * 40, request_id=str(uuid4()), started=1700000000)

    def run(action, **extra):
        return provider.provider_request(request | {'action': action} | extra, client)

    return run, request, calls, sent, data


def test_dispatch_only_to_box_client_group_nonowner_evidence(helper):
    run, _request, calls, sent, data = helper
    result = run('poll')
    assert result['pulls'] == [{'pr': 42, 'head': 'a' * 40, 'events': ['pull:33:' + 'a' * 40]}]
    result = run('dispatch')
    assert result['status'] == 'received'
    assert result['events'] == ['issue:13']
    assert data['diff'] in sent[0]['text']
    assert 'synthetic private change' not in str(result)
    assert run('receipt')['status'] == 'received'
    assert [r['op'] for r in sent] == ['deliver_connected', 'check_receipt']
    assert not any(payload for path, payload in calls)
    data['diff'] = 'a' * 4001
    assert run('dispatch')['status'] == 'unsupported'
    assert len(sent) == 2


def test_post_exact_commit_and_check_receipt(helper):
    run, request, calls, _, _ = helper
    result = run('post', text='One comment')
    assert result['receipt'] == 90
    assert run('posted', text='One comment') == result
    assert run('posted', text='Other')['status'] == 'unknown'
    assert run('posted', text='One comment', started=1800000000)['status'] != 'posted'
    assert run('post', text='One comment')['status'] == 'changed'
    assert [payload for path, payload in calls if payload] == [
        {'commit_id': request['head'], 'body': 'One comment', 'event': 'COMMENT'}
    ]


@pytest.mark.parametrize('change', ['head', 'account', 'repo', 'connection', 'deadline', 'branch', 'checkout', 'rules'])
def test_changes_stop_send_and_post(helper, change):
    from pathlib import Path

    run, request, calls, sent, data = helper
    extra = {}
    if change == 'account':
        data['login'] = 'someone'
    elif change == 'head':
        data['pull']['head']['sha'] = 'b' * 40
    elif change == 'repo':
        extra['source'] = request['source'] | {'repo': 'org/other'}
    elif change == 'deadline':
        extra['deadline'] = 1
    elif change == 'rules':
        (Path(request['target']['worktree']) / 'AGENTS.md').write_text('Changed')
    else:
        key = 'worktree' if change == 'checkout' else change
        extra['target'] = request['target'] | {key: 'different'}
    for action in ('dispatch', 'post', 'receipt', 'posted'):
        try:
            assert run(action, text='Some words', **extra)['status'] == 'changed'
        except (ValueError, TimeoutError):
            assert change in ('deadline', 'branch')
    assert not sent and not any(payload for _, payload in calls)


def test_only_fixed_github_tls_no_redirect(monkeypatch, tmp_path):
    import time

    from brain_dongle.console import provider

    calls = []

    class TLS:
        def __init__(self, host, **kwargs):
            assert host == 'api.github.com'

        def request(self, method, path, body, headers):
            calls.append((method, path))
            assert headers['Authorization'] == 'Bearer synthetic'

        def getresponse(self):
            return self

        def close(self):
            pass

        status = 302

    def gh(_, *args):
        assert args == ('gh', 'auth', 'token', '--hostname', 'github.com')
        return 'synthetic'

    monkeypatch.setattr(provider, 'command', gh)
    monkeypatch.setattr(provider.http.client, 'HTTPSConnection', TLS)
    request = {'target': {'worktree': str(tmp_path)}, 'deadline': time.time() + 60}
    with pytest.raises(ValueError):
        provider.GitHub(request, 'acme/payments').api('/pulls/42')
    assert calls == [('GET', '/repos/acme/payments/pulls/42')]


def test_ssh_loads_only_fixed_installed_bytes(tmp_path, monkeypatch):
    import hashlib
    import json
    import os
    import pwd
    import shlex
    import subprocess
    import sys
    import time
    from importlib import resources

    from brain_dongle.console import install
    from brain_dongle.console.connection import Connection
    from tests.test_console_connected import CLIENT
    from tests.test_console_roster import ENDPOINT, TARGET

    monkeypatch.setenv('HOME', str(tmp_path))
    target = TARGET | CLIENT | {'mode': 'plan', 'user': pwd.getpwuid(os.getuid()).pw_name}
    deadline = time.time() + 60
    sources = {name: resources.files('brain_dongle.console').joinpath(name).read_text() for name in install.FILES}
    assert install.handle(
        {
            'target': target,
            'deadline': deadline,
            'op': 'install',
            'questions': True,
            'updates': False,
            'sources': sources,
        }
    ) == {'status': 'ok'}
    peer = Connection()
    monkeypatch.setattr(peer, 'resolve', lambda alias: ENDPOINT | {'user': target['user']})
    original = subprocess.run

    def fake_ssh(argv, **kwargs):
        assert argv[0] == 'ssh'
        assert argv[-2] == target['alias']
        request = json.loads(kwargs['input'])
        assert request['target'] == target
        assert request['hashes'] == {name: hashlib.sha256(body.encode()).hexdigest() for name, body in sources.items()}
        _, isolated, opt, script = shlex.split(argv[-1])
        assert (isolated, opt) == ('-I', '-c')
        # No client socket, so even a valid installation cannot allow the provider call.
        kwargs['env'] = {'HOME': str(tmp_path), 'PATH': ''}
        return original([sys.executable, isolated, opt, script], **kwargs)

    monkeypatch.setattr(subprocess, 'run', fake_ssh)
    assert peer.provider(target, action='preview', deadline=deadline) == {'status': 'changed'}


def test_create_review_accepts_http_200(monkeypatch, tmp_path):
    import json
    import time
    from unittest.mock import Mock

    from brain_dongle.console import provider

    payload = {'commit_id': 'a' * 40, 'body': 'One comment', 'event': 'COMMENT'}
    response = {'id': 123, 'state': 'COMMENTED', 'commit_id': payload['commit_id'], 'body': payload['body']}
    tls = Mock()
    result = tls.getresponse.return_value
    result.status = 200
    result.getheader.return_value = ''
    result.read.return_value = json.dumps(response).encode()
    monkeypatch.setattr(provider.http.client, 'HTTPSConnection', lambda *a, **k: tls)
    monkeypatch.setattr(provider, 'command', lambda *args: 'synthetic')
    request = {'target': {'worktree': str(tmp_path)}, 'deadline': time.time() + 60}
    api = provider.GitHub(request, 'acme/payments')
    assert api.api('/pulls/42/reviews', payload=payload) == response
    assert tls.request.call_args.args == ('POST', '/repos/acme/payments/pulls/42/reviews')
    assert json.loads(tls.request.call_args.kwargs['body']) == payload
