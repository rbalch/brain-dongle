"""Run the real fixed wire protocol against a synthetic Slack thread."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from brain_dongle.console import ConsoleService, remote
from brain_dongle.console.ssh import SSHBox
from tests.test_console import FULL, OWNER, grant
from tests.test_console_box import BOX, WATCH


@pytest.fixture
def thread(db, monkeypatch):
    calls = []
    who = {'team_id': 'T1', 'user_id': 'U1', 'can_reply': True}
    messages = [{'ts': '123.456', 'text': 'https://github.com/demo/test/pull/42'}]

    def slack(method, **params):
        if method == 'auth.test':
            return who
        if method == 'conversations.replies':
            return {'messages': messages}
        assert method == 'chat.postMessage'
        calls.append(params)
        messages.append(params | {'user': 'U1', 'ts': '456.789'})
        return {'channel': params['channel'], 'ts': '456.789'}

    def wire(argv, **kwargs):
        assert db.info.transaction_status == 0
        assert 'sensitive' not in ' '.join(argv)
        result = remote.handle(json.loads(kwargs['input']))
        return SimpleNamespace(stdout=json.dumps(result))

    monkeypatch.setattr(remote, 'checkout', lambda t: t == BOX)
    monkeypatch.setattr(remote, 'slack', slack)
    monkeypatch.setattr('subprocess.run', wire)
    service = ConsoleService(db, box=SSHBox())
    grant(
        service,
        target=BOX,
        thread=WATCH['thread'],
        reads=['thread'],
        policy=FULL | {'reply': True},
        until=datetime.now(UTC) + timedelta(hours=1),
    )
    return service, calls, who


def test_exact_reply_once(thread):
    service, calls, _ = thread
    service.poll()
    (item,) = service.inbox()
    key = item['id']
    assert item['kind'] == 'reply' and item['state'] == 'pending'
    text = 'sensitive <@U2>'
    service.decide(key, 1, 'edit', actor=OWNER, text=text)
    service.decide(key, 1, 'approve', actor=OWNER)
    assert not calls
    service.decide(key, 2, 'approve', actor=OWNER)
    service.decide(key, 2, 'approve', actor=OWNER)
    (post,) = calls
    assert post['channel'] == 'C1' and post['thread_ts'] == '123.456'
    assert json.loads(post['blocks'])[0]['text'] == {'type': 'plain_text', 'text': text, 'emoji': False}
    assert post['mrkdwn'] == post['unfurl_links'] == post['link_names'] == 'false'
    assert service.detail(key)['state'] == 'received'


def test_read_only_token(thread):
    service, calls, who = thread
    who['can_reply'] = False
    service.poll()
    (item,) = service.inbox()
    assert item['draft'] and item['state'] == 'manual'
    service.decide(item['id'], 1, 'approve', actor=OWNER)
    assert not calls


@pytest.mark.parametrize('field', ['user_id', 'team_id', 'can_reply'])
def test_changed_sender(thread, field):
    service, calls, who = thread
    service.poll()
    (item,) = service.inbox()
    who[field] = False
    service.decide(item['id'], 1, 'approve', actor=OWNER)
    assert service.detail(item['id'])['state'] == 'changed'
    assert not calls


def test_lost_company_reply(thread, monkeypatch):
    service, calls, _ = thread
    service.poll()
    (item,) = service.inbox()
    box = service.box
    send = box.dispatch

    def lose(*args):
        send(*args)
        raise TimeoutError

    monkeypatch.setattr(box, 'dispatch', lose)
    service.decide(item['id'], 1, 'approve', actor=OWNER)
    assert service.detail(item['id'])['state'] == 'unknown'
    service.receipt(item['id'])
    assert service.detail(item['id'])['state'] == 'received'
    assert len(calls) == 1


def test_own_reply_does_not_start_a_new_request(thread, monkeypatch):
    service, calls, _ = thread
    service.poll()
    (item,) = service.inbox()
    service.decide(item['id'], 1, 'approve', actor=OWNER)
    now = service.now()
    service.now = lambda: now + timedelta(seconds=61)
    service.poll()
    assert service.detail(item['id'])['state'] == 'received'
    assert service.detail(item['id'])['revision'] == 1
    slack = remote.slack

    def followup(method, **kwargs):
        result = slack(method, **kwargs)
        if method == 'conversations.replies':
            result['messages'].append({'user': 'U2', 'ts': '457.999', 'text': 'Another question'})
        return result

    monkeypatch.setattr(remote, 'slack', followup)
    service.now = lambda: now + timedelta(seconds=122)
    service.poll()
    assert service.detail(item['id'])['revision'] == 2
    assert len(calls) == 1
