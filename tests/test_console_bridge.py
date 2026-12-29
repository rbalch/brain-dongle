"""Real owner-only sockets and disposable grants, with no SSH or client login."""

import json
import os
import subprocess
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from brain_dongle.console import bridge

USER = 'worker'
LOGIN = {
    'company': 'acme',
    'user': USER,
    'alias': 'work',
    'host': 'work.invalid',
    'port': 22,
    'host_id': 'ssh-ed25519 ' + 'A' * 68,
}
SESSION = '496a4cdc-69e1-4893-91ac-b685e27e0181'


@pytest.fixture
def connected(monkeypatch):
    with tempfile.TemporaryDirectory(dir='/tmp') as path:
        monkeypatch.setattr(bridge.pwd, 'getpwuid', lambda uid: SimpleNamespace(pw_name=USER))
        monkeypatch.setenv('HOME', path)
        monkeypatch.setenv('HERDR_PANE_ID', 'w1:p1')
        monkeypatch.delenv('HERDR_SESSION', raising=False)
        project = Path(path) / 'demo'
        project.mkdir()
        monkeypatch.chdir(project)
        root = Path(path) / '.local/share/brain-dongle/console'
        root.mkdir(mode=0o700, parents=True)
        grant = root / 'grant.json'
        grant.write_text(json.dumps(LOGIN | {'expires': time.time() + 60, 'questions': True, 'updates': True}))
        grant.chmod(0o600)
        with ThreadPoolExecutor(max_workers=4) as pool:
            client = bridge.Bridge('Codex', 'plan')
            try:
                client.ready(SESSION)
                yield client, pool, grant
            finally:
                client.close()


def req(op='clients', **extra):
    return {'op': op, 'target': LOGIN, 'deadline': time.time() + 60, **extra}


def row(**kwargs):
    result = bridge.exchange(req(**kwargs))
    assert result['status'] == 'ok'
    [client] = result['clients']
    return client


def delivery(kind='assignment', text='Inspect', **kwargs):
    target = LOGIN | row(questions=True)
    if 'prompt' in target:
        target['question'] = target.pop('prompt')['question']
    return req('deliver_connected', target=target, kind=kind, revision=1, text=text, request_id=str(uuid4())) | kwargs


def receipt(request):
    return bridge.exchange({k: v for k, v in request.items() if k != 'text'} | {'op': 'check_receipt'})


def test_delivery_waits_for_evidence_and_replays_only_receipt(connected):
    client, pool, grant = connected
    assert next(grant.parent.glob('*.sock')).stat().st_mode & 0o077 == 0
    request = delivery()
    next_goal = pool.submit(client.take)
    sent = pool.submit(bridge.exchange, request)
    assert next_goal.result(timeout=2) == 'Inspect'
    assert not sent.done()
    client.started()
    assert sent.result() == {'status': 'received'}
    assert receipt(request) == {'status': 'received'}
    client.idle()
    assert bridge.exchange(request) == {'status': 'received'}
    assert bridge.exchange(request | {'text': 'Instead'}) == {'status': 'changed'}
    assert receipt(request | {'kind': 'handoff'}) == {'status': 'changed'}
    client.close()
    assert client.take() is None and not list(grant.parent.glob('*.sock'))


@pytest.mark.parametrize(
    'field',
    [
        'agent',
        'session',
        'company',
        'user',
        'alias',
        'host',
        'host_id',
        'port',
        'connection',
        'worktree',
        'herdr_session',
        'mode',
        'pane_id',
    ],
)
def test_wrong_destination(connected, field):
    request = delivery()
    request['target'][field] = 'other'
    assert bridge.exchange(request) == {'status': 'changed'}


@pytest.mark.parametrize(
    'change', [{'revision': True}, {'kind': 'answer'}, {'text': '\x1b[2J'}, {'deadline': 0}, {'request_id': '../bad'}]
)
def test_invalid_send(connected, change):
    assert bridge.exchange(delivery() | change) == {'status': 'changed'}


def test_prompt_reply_and_terminal_race(connected):
    client, pool, _ = connected
    client.update('Synthetic progress')
    waiting = pool.submit(client.ask, 'Retry?', choices=('Yes', 'No'), free_reply=False, kind='feedback')
    wait_for_question()
    assert 'prompt' not in row() and 'update' not in row()
    assert row(updates=True)['update'] == 'Synthetic progress'
    request = delivery('feedback', 'Yes')
    for change in [{'kind': 'answer'}, {'revision': 2}, {'text': 'Other'}]:
        assert bridge.exchange(request | change) == {'status': 'changed'}
    sent = pool.submit(bridge.exchange, request)
    assert waiting.result(timeout=2) == 'Yes'
    assert not client.local_answer(request['target']['question'], 'No')
    client.started()
    assert sent.result() == {'status': 'received'}
    assert 'prompt' not in row(questions=True)
    again = pool.submit(client.ask, 'Retry?')
    wait_for_question()
    assert bridge.exchange(request | {'request_id': str(uuid4())}) == {'status': 'changed'}
    other = delivery('answer', 'No')
    assert client.local_answer(other['target']['question'], 'Yes')
    assert again.result(timeout=2) == 'Yes'
    assert bridge.exchange(other) == {'status': 'changed'}


def wait_for_question():
    for _ in range(100):
        if row()['state'] == 'waiting':
            return
        time.sleep(0.01)
    pytest.fail('did not see question')


def test_changed_grant_blocks_pending_answer(connected):
    client, pool, grant = connected
    response = pool.submit(client.ask, 'Choose')
    wait_for_question()
    request = delivery('answer')
    grant.write_text(json.dumps(LOGIN | {'company': 'north', 'expires': time.time() + 60}))
    assert bridge.exchange(request) == {'status': 'changed'}
    assert response.result(timeout=3) is None


def test_lost_acknowledgment_does_not_repeat(connected, monkeypatch):
    client, pool, _ = connected
    monkeypatch.setattr(bridge, 'ACK_TIMEOUT', 0.1)
    request = delivery('handoff')
    queued = pool.submit(client.take)
    assert bridge.exchange(request) == {'status': 'unknown'}
    assert queued.result(timeout=2) == 'Inspect'
    assert bridge.exchange(request) == {'status': 'unknown'}
    assert receipt(request) == {'status': 'unknown'}
    client.started()
    assert receipt(request) == {'status': 'received'}
    client.idle()
    client.close()
    assert client.take() is None


def test_expiring_question_drops_text(connected, monkeypatch):
    client, pool, _ = connected
    monkeypatch.setattr(bridge, 'QUESTION_TIMEOUT', 0.2)
    response = pool.submit(client.ask, 'Choose')
    wait_for_question()
    request = delivery('answer')
    assert response.result(timeout=2) is None
    assert bridge.exchange(request) == {'status': 'changed'}
    assert 'Choose' not in json.dumps(row(questions=True))


def test_private_grant_limits_even_on_explicit_request(connected):
    client, pool, grant = connected
    client.close()
    grant.write_text(json.dumps(LOGIN | {'expires': time.time() + 60, 'questions': False, 'updates': False}))
    local = bridge.Bridge('Claude', 'work')
    try:
        local.ready(SESSION)
        local.update('Private update')
        response = pool.submit(local.ask, 'Private question')
        wait_for_question()
        assert 'Private' not in json.dumps(row(questions=True, updates=True))
        with local.lock:
            assert local.prompt
            question = local.prompt['question']
        request = delivery('answer')
        request['target']['question'] = question
        assert bridge.exchange(request) == {'status': 'changed'}
        assert local.local_answer(question, 'Local')
        assert response.result(timeout=2) == 'Local'
    finally:
        local.close()


def test_permission_changes_stop_discovery(connected):
    _, _, grant = connected
    grant.chmod(0o644)
    assert bridge.exchange(req()) == {'status': 'changed'}


def test_socket_name_cannot_replace_existing_file(connected):
    client, _, _ = connected
    client.path.unlink()
    client.path.write_text('other')
    client.close()
    assert client.path.read_text() == 'other'


def test_cannot_claim_without_client_read(connected, monkeypatch):
    client, pool, _ = connected
    monkeypatch.setattr(bridge, 'ACK_TIMEOUT', 0.1)
    request = delivery()
    reply = pool.submit(bridge.exchange, request)
    for _ in range(100):
        if row()['state'] == 'working':
            break
        time.sleep(0.001)
    client.started()
    assert reply.result() == {'status': 'unknown'}


def git(*args):
    env = {'PATH': os.environ['PATH'], 'HOME': str(Path.home()), 'GIT_CONFIG_NOSYSTEM': '1'}
    return subprocess.run(
        ['git', '-c', 'user.name=Demo', '-c', 'user.email=demo@example.invalid', *args],
        env=env,
        check=True,
        text=True,
        capture_output=True,
    ).stdout.strip()


@pytest.fixture
def checked_out(connected):
    git('init', '-b', 'topic')
    git('commit', '--allow-empty', '-m', 'initial')
    return connected, {'branch': 'topic', 'head': git('rev-parse', 'HEAD')}


@pytest.mark.parametrize('change', ['branch', 'commit', 'unavailable'])
def test_change_in_same_folder_prevents_delivery(checked_out, monkeypatch, change):
    (client, _, _), facts = checked_out
    monkeypatch.setattr(bridge, 'ACK_TIMEOUT', 0.1)
    request = delivery()
    request['target'].update(facts)
    if change == 'branch':
        git('switch', '-c', 'other')
    elif change == 'commit':
        git('commit', '--allow-empty', '-m', 'next')
    else:
        monkeypatch.setenv('PATH', '.')
    assert bridge.exchange(request) == {'status': 'changed'}
    assert row()['state'] == 'idle' and client.payload is None


def test_checkout_checks_ignore_env_and_keep_receipts(checked_out, monkeypatch):
    (client, pool, _), facts = checked_out
    # An inherited checkout override and a tool from the repo must not select the Git source.
    with monkeypatch.context() as patch:
        patch.setenv('GIT_DIR', str(Path.home() / 'other'))
        Path('git').write_text('#!/bin/sh\nexit 1\n')
        Path('git').chmod(0o700)
        patch.setenv('PATH', f'.:{Path.cwd()}:{os.environ["PATH"]}')
        request = delivery()
        request['target'].update(facts)
        goal = pool.submit(client.take)
        sent = pool.submit(bridge.exchange, request)
        assert goal.result(timeout=3) == 'Inspect'
        client.started()
        assert sent.result() == {'status': 'received'}
    git('commit', '--allow-empty', '-m', 'after delivery')
    assert receipt(request) == {'status': 'received'}


def test_changed_checkout_after_queue_rejects_before_read(checked_out, monkeypatch):
    (client, _, _), facts = checked_out
    monkeypatch.setattr(bridge, 'ACK_TIMEOUT', 0.1)
    request = delivery()
    request['target'].update(facts)
    assert bridge.exchange(request) == {'status': 'unknown'}
    git('switch', '-c', 'other')
    assert client.take() is None
    assert receipt(request) == {'status': 'changed'}


def test_feedback_carries_only_the_active_assignment(connected):
    client, pool, _ = connected
    request = delivery()
    sent = pool.submit(bridge.exchange, request)
    assert client.take() == 'Inspect'
    client.started()
    assert sent.result() == {'status': 'received'}
    for expected in (request['request_id'], None):
        prompt = pool.submit(client.ask, 'Draft', kind='feedback')
        wait_for_question()
        data = row(questions=True)['prompt']
        assert client.local_answer(data['question'], 'Yes')
        assert prompt.result(timeout=2) == 'Yes'
        client.idle()
        assert data.get('assignment') == expected


@pytest.mark.parametrize(
    'text', ['-----BEGIN PRIVATE KEY-----', 'ghp_' + 'x' * 24, 'Bearer fake-test-token', 'api_key=example123']
)
def test_credentials_cannot_cross_the_connector(connected, text, monkeypatch):
    client, _, _ = connected
    monkeypatch.setattr(client, '_consume', lambda *args: pytest.fail('opened unsafe prompt'))
    client.update(text)
    assert 'update' not in row(updates=True)
    assert client.ask(text, kind='feedback') is None
    assert client.ask('Choose', choices=[text]) is None


def test_unsafe_checkout_stays_on_box(connected, monkeypatch):
    client, _, _ = connected
    path = '/demo/ghp_' + 'x' * 24
    monkeypatch.setattr(bridge.os, 'getcwd', lambda: path)
    client.info['worktree'] = path
    assert bridge.exchange(req()) == {'status': 'ok', 'clients': []}
    with pytest.raises(ValueError):
        bridge.Bridge('Claude', 'plan')
