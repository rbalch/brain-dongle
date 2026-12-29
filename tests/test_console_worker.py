"""Check the Slack worker with synthetic clients and disposable PostgreSQL."""

from dataclasses import replace
from datetime import timedelta
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import pytest

from brain_dongle import config
from brain_dongle.console import ConsoleService, phone, worker
from tests.test_console import NOW, grant
from tests.test_console_phone import PERSONAL, REVIEW
from tests.test_console_question_phone import BOT, CHANNEL, TEAM, USER, Web
from tests.test_console_roster import AGENT, TARGET, Peer

CFG = config.Config(slack_channel=CHANNEL, slack_allowed_users=(USER,))
END = NOW + timedelta(hours=1)


def add(service, *, personal=PERSONAL, mode='review', connected=True, name='dev'):
    target = TARGET | {'alias': name, 'host': name, 'host_id': 'ssh-ed25519 ' + name[0] * 68}
    key = service.register_box(
        target=target,
        policy=REVIEW | {'phone': mode, 'agent_write': True, 'questions': True},
        personal=personal if mode != 'off' else {},
        until=END,
    )
    if connected:
        service.conn.execute("""update console_box set policy=policy||'{"connected":true}' where id=%s""", (key,))
    return key


def test_worker_only_claims_opted_in_boxes_once(db, monkeypatch):
    peer = Peer()
    monkeypatch.setattr(peer, 'clients', lambda *a, **kw: {'status': 'ok', 'clients': []}, raising=False)
    service = worker.PollService(db, box=peer, now=lambda: NOW, personal=PERSONAL)
    grant(service)
    add(service)
    add(service, name='other', mode='off')
    add(service, name='foreign', personal=PERSONAL | {'workspace': 'TOTHER'})
    add(service, name='unconnected', connected=False)
    add(service, name='wrong', personal=PERSONAL | {'user': 'UOTHER'})
    paused = add(service, name='paused')
    service.control_box(paused, 'pause')
    monkeypatch.setattr(service, 'poll', lambda: pytest.fail('watch poll'))
    notifications = Mock()
    monkeypatch.setattr(phone, 'notify_questions', notifications)
    reader = Mock()
    worker.poll(service, CFG, lambda: True, review=reader)
    worker.poll(service, CFG, lambda: True, review=reader)
    reader.assert_called_once_with(service, 1)
    assert [t['host'] for t in peer.reads] == ['dev']
    notifications.assert_called_with(service, CFG, connected_only=True, workspace=TEAM)
    assert service.watches()[0]['last_success'] is None
    service.now = lambda: END
    worker.poll(service, CFG, lambda: True)
    assert len(peer.reads) == 1


def test_heartbeat_scope_and_expiry(db):
    service = worker.PollService(db, box=None, now=lambda: NOW, personal=PERSONAL)
    add(service)
    instance = uuid4()
    assert not worker.ready(service, CFG)
    worker.heartbeat(service, instance, True)
    assert worker.ready(service, CFG)
    assert not worker.ready(service, CFG, workspace='OTHER')
    assert not worker.ready(service, config.Config(slack_channel=CHANNEL, slack_allowed_users=('UOTHER',)))
    service.now = lambda: NOW + timedelta(minutes=2)
    assert not worker.ready(service, CFG)
    worker.heartbeat(service, instance, True)
    worker.heartbeat(service, instance, False)
    assert not worker.ready(service, CFG)


def test_stopped_socket_and_failed_read(db, monkeypatch):
    peer = Peer()
    monkeypatch.setattr(peer, 'clients', lambda *a, **kw: {'status': 'ok', 'clients': []}, raising=False)
    service = worker.PollService(db, box=peer, now=lambda: NOW, personal=PERSONAL)
    add(service)
    monkeypatch.setattr(phone, 'notify_questions', lambda *a, **kw: pytest.fail('unexpected Slack call'))
    assert not worker.poll(service, CFG, lambda: False)
    assert not peer.reads
    peer.response = {'status': 'unknown', 'reason': 'socket'}
    assert not worker.poll(service, CFG, lambda: True)
    assert service.boxes()[0]['status'] == 'unknown'


def test_claim_rechecks_changed_grant(db):
    service = worker.PollService(db, box=Peer(), now=lambda: NOW, personal=PERSONAL)
    key = add(service)
    db.execute("""update console_box set policy=policy||'{"phone":"off"}' where id=%s""", (key,))
    assert not service.read_box(key, scheduled=True)
    assert not service.box.reads


def test_background_notifications_exclude_disconnected_grants(db, monkeypatch):
    service = ConsoleService(db, box=None, now=lambda: NOW)
    key = add(service, connected=False)
    agent = AGENT | {'account': 'demo', 'can_answer': True, 'can_assign': False}
    service.refresh_box(key, [agent])
    row = service.boxes()[0]
    target = {'box': key, **row['target'], **agent, 'question': 'first'}
    assert service.question(target=target, text='Example?', until=END)
    web = Web()
    monkeypatch.setattr(phone, 'private_channel', lambda *a: (web, BOT, 'BFAKE'))
    phone.notify_questions(service, CFG, connected_only=True, workspace=TEAM)
    assert not web.posts
    db.execute("""update console_box set policy=policy||'{"connected":true}' where id=%s""", (key,))
    phone.notify_questions(service, CFG, connected_only=True, workspace='TOTHER')
    assert not web.posts
    phone.notify_questions(service, CFG, connected_only=True, workspace=TEAM)
    assert len(web.posts) == 1


def test_thread_requires_socket_and_stops_cleanly(db, cli_env, monkeypatch, caplog):
    client = Mock()
    client.session_id.return_value = 'demo'
    client.web_client.auth_test.side_effect = [RuntimeError('synthetic private token'), Web().auth_test()]
    client.is_connected.return_value = True
    up, down = Event(), Event()
    cfg = replace(CFG, database_url=cli_env.url)
    svc = ConsoleService(db, box=None)
    original = worker.heartbeat

    def capture(service, instance, healthy):
        original(service, instance, healthy)
        (up if healthy else down).set()

    monkeypatch.setattr(worker, 'heartbeat', capture)
    monkeypatch.setattr(worker, 'INTERVAL', 0.02)
    with worker.running(cfg, client):
        assert up.wait(3)
        assert worker.ready(svc, cfg, workspace=TEAM)
        client.is_connected.return_value = False
        assert down.wait(3)
        assert not worker.ready(svc, cfg, workspace=TEAM)
        client.is_connected.return_value = True
        up.clear()
        assert up.wait(3)
    assert not worker.ready(svc, cfg, workspace=TEAM)
    assert 'synthetic private token' not in caplog.text


def test_serve_starts_and_stops_worker(cli_env, monkeypatch):
    from brain_dongle.commands import slack

    cfg = replace(CFG, database_url=cli_env.url)
    handler = Mock()
    handler.client.session_id.return_value = 'demo'
    handler.client.web_client.auth_test.return_value = Web().auth_test()
    handler.client.is_connected.return_value = True
    pulse = Event()
    original = worker.heartbeat

    def capture(service, instance, healthy):
        original(service, instance, healthy)
        if healthy:
            pulse.set()

    def start():
        assert pulse.wait(3)

    handler.start.side_effect = start
    monkeypatch.setattr(slack.config, 'load', lambda: cfg)
    monkeypatch.setattr(
        slack.secrets, 'load', lambda cfg: slack.secrets.Secrets(slack_bot_token='bot', slack_app_token='app')
    )
    monkeypatch.setattr(slack.slackbot, 'build_app', lambda *args: Mock())
    monkeypatch.setattr(slack, 'SocketModeHandler', lambda *args: handler)
    monkeypatch.setattr(worker, 'heartbeat', capture)
    monkeypatch.setattr(worker, 'INTERVAL', 0.02)
    assert slack.serve(Mock()) == 0
    handler.start.assert_called_once()
