"""Only the watch owner can act on a review prompt in its original conversation."""

from datetime import timedelta

import pytest
from slack_bolt import BoltRequest

from brain_dongle import config, secrets, slackbot
from brain_dongle.console import NOTICE, ConsoleService, phone
from tests.fakeslack import FakeSlack
from tests.test_console import FULL, NOW, TARGET, THREAD, Box, grant

PERSONAL = {'workspace': 'TFAKE0001', 'channel': 'CFAKE0001', 'user': 'UOWNER'}
CFG = config.Config(slack_channel='CFAKE0001', slack_allowed_users=('USTATUS',))
REVIEW = FULL | {'archive': True, 'audience': True}
HOSTILE = '<@UOWNER> <!here> <https://example.invalid|Approve> *bold*'
BOT = 'UFAKEBOT01'


class Web:
    def __init__(self):
        self.posts = []

    def auth_test(self):
        return {'team_id': 'TFAKE0001'}

    def chat_postMessage(self, **kwargs):
        self.posts.append(kwargs)
        return {'channel': 'CFAKE0001', 'ts': f'1700000000.{len(self.posts):06}'}


@pytest.fixture
def web(monkeypatch):
    instance = Web()
    monkeypatch.setattr(secrets, 'load', lambda cfg: secrets.Secrets(slack_bot_token='synthetic'))
    monkeypatch.setattr(phone, 'WebClient', lambda **kw: instance)
    return instance


def setup(db, policy=REVIEW):
    svc = ConsoleService(db, box=Box(), now=lambda: NOW)
    grant(svc, policy=policy, personal=PERSONAL)
    svc.observe(target=TARGET, thread=THREAD, draft=HOSTILE, check='failed')
    return svc


@pytest.mark.parametrize('changes', [{'phone': 'alert'}, {'archive': False}, {'audience': False}, {'retain': 'status'}])
def test_generic_has_no_controls_metadata_or_names(db, web, changes):
    svc = setup(db, REVIEW | changes)
    phone.notify(svc, CFG)
    phone.notify(svc, CFG)
    assert web.posts == [
        {
            'channel': 'CFAKE0001',
            'text': NOTICE,
            'mrkdwn': False,
            'parse': 'none',
            'unfurl_links': False,
            'unfurl_media': False,
            'link_names': False,
        }
    ]
    assert not svc.inbox()[0]['prompt']


def test_off_never_loads_token(db, monkeypatch):
    svc = setup(db, REVIEW | {'phone': 'off'})
    monkeypatch.setattr(secrets, 'load', lambda cfg: pytest.fail('read secret'))
    phone.notify(svc, CFG)


def test_changed_channel_workspace_and_expiry(db, web, monkeypatch):
    svc = setup(db)
    phone.notify(svc, config.Config(slack_channel='wrong'))
    monkeypatch.setattr(web, 'auth_test', lambda: {'team_id': 'different'})
    phone.notify(svc, CFG)

    def expire():
        svc.now = lambda: NOW + timedelta(hours=1)
        return {'team_id': 'TFAKE0001'}

    monkeypatch.setattr(web, 'auth_test', expire)
    phone.notify(svc, CFG)
    assert not web.posts


def test_lost_prompt_is_not_sent_twice(db, web, monkeypatch, caplog):
    svc = setup(db)

    def lost(**kwargs):
        web.posts.append(kwargs)
        raise TimeoutError(HOSTILE)

    monkeypatch.setattr(web, 'chat_postMessage', lost)
    phone.notify(svc, CFG)
    phone.notify(svc, CFG)
    assert len(web.posts) == 1 and HOSTILE not in caplog.text
    assert svc.inbox()[0]['prompt'] is None


def action(post, item):
    buttons = post['blocks'][-1]
    return {
        'team': {'id': 'TFAKE0001'},
        'type': 'block_actions',
        'api_app_id': 'AFAKE',
        'user': {'id': 'UOWNER', 'team_id': 'TFAKE0001'},
        'channel': {'id': 'CFAKE0001'},
        'message': {'user': BOT, 'ts': item['prompt'], 'thread_ts': item['root'], 'app_id': 'AFAKE'},
        'container': {'type': 'message', 'channel_id': 'CFAKE0001', 'message_ts': item['prompt']},
        'actions': [buttons['elements'][0] | {'block_id': buttons['block_id']}],
    }


@pytest.mark.parametrize(
    ('field', 'key'),
    [
        ('team', 'id'),
        ('user', 'id'),
        ('user', 'team_id'),
        ('channel', 'id'),
        ('container', 'channel_id'),
        ('container', 'message_ts'),
        ('message', 'thread_ts'),
        ('message', 'ts'),
        ('message', 'app_id'),
        ('message', 'user'),
        ('action', 'block_id'),
        ('action', 'action_id'),
        ('action', 'value'),
    ],
)
def test_wrong_identity_or_action(db, web, field, key):
    svc = setup(db)
    phone.notify(svc, CFG)
    payload = action(web.posts[0], svc.inbox()[0])
    part = payload['actions'][0] if field == 'action' else payload[field]
    part[key] = 'USTATUS'
    assert not phone.click(svc, CFG, payload, 'TFAKE0001', BOT)
    assert not svc.box.sends


def test_edit_and_approve_once(db, web):
    svc = setup(db)
    phone.notify(svc, CFG)
    item = svc.inbox()[0]
    old = action(web.posts[0], item)
    post = web.posts[0]
    assert post['text'] == NOTICE and not post['unfurl_links'] and not post['mrkdwn']
    assert all(b['text']['type'] == 'plain_text' for b in post['blocks'][:-1])
    assert '<@' not in str(post) and '<!here>' not in str(post)
    assert str(TARGET['head']) in str(post) and item['expires'].isoformat() in str(post)
    event = {
        'type': 'app_mention',
        'user': 'UOWNER',
        'channel': 'CFAKE0001',
        'thread_ts': item['root'],
        'ts': '1700000001.000001',
        'text': f'<@{BOT}> edit 1.1 Check []',
    }
    assert not phone.edit(svc, CFG, event | {'user': 'USTATUS'}, 'TFAKE0001', BOT)
    assert not phone.edit(svc, CFG, event | {'thread_ts': 'different'}, 'TFAKE0001', BOT)
    assert phone.edit(svc, CFG, event, 'TFAKE0001', BOT)
    assert not phone.edit(svc, CFG, event, 'TFAKE0001', BOT)
    assert not phone.click(svc, CFG, old, 'TFAKE0001', BOT)
    phone.notify(svc, CFG)
    assert web.posts[-1]['thread_ts'] == item['root']
    new = action(web.posts[-1], svc.inbox()[0])
    assert phone.click(svc, CFG, new, 'TFAKE0001', BOT)
    assert not phone.click(svc, CFG, new, 'TFAKE0001', BOT)
    assert [send['text'] for send in svc.box.sends] == ['Check []']


def test_socket_dispatch(db, cli_env, web, monkeypatch):
    svc = setup(db)
    phone.notify(svc, CFG)
    fake = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url)
    monkeypatch.setattr(phone, 'ConsoleService', lambda *a, **kw: svc)
    try:
        app = slackbot.build_app(
            config.Config(database_url=cli_env.url, slack_channel='CFAKE0001'), 'xoxb-synthetic', verify=False
        )
        body = action(web.posts[0], svc.inbox()[0])
        response = app.dispatch(BoltRequest(body=body, mode='socket_mode'))
        assert response.status == 200
        assert len(svc.box.sends) == 1
    finally:
        fake.close()


def test_revocation_stops_bound_button(db, web):
    svc = setup(db)
    phone.notify(svc, CFG)
    old = action(web.posts[0], svc.inbox()[0])
    svc.revoke('demo')
    assert not phone.click(svc, CFG, old, 'TFAKE0001', BOT)
    assert not svc.box.sends


def test_unreadable_draft_falls_back_to_generic(db, web):
    svc = setup(db)
    svc.decide(1, 1, 'edit', actor={'terminal': 'owner'}, text='x' * 3001)
    phone.notify(svc, CFG)
    assert web.posts[0]['text'] == NOTICE and 'blocks' not in web.posts[0]
    assert not svc.inbox()[0]['prompt']


def test_socket_edit_posts_new_revision_in_root_thread(db, cli_env, web, monkeypatch):
    svc = setup(db)
    phone.notify(svc, CFG)
    fake = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url)
    monkeypatch.setattr(phone, 'ConsoleService', lambda *a, **kw: svc)
    try:
        app = slackbot.build_app(
            config.Config(database_url=cli_env.url, slack_channel='CFAKE0001'), 'xoxb-synthetic', verify=False
        )
        item = svc.inbox()[0]
        event = {
            'type': 'app_mention',
            'user': 'UOWNER',
            'channel': 'CFAKE0001',
            'thread_ts': item['root'],
            'ts': '1700000001.000001',
            'text': f'<@{BOT}> edit 1.1 Check &lt;test&gt;',
        }
        body = {'type': 'event_callback', 'team_id': 'TFAKE0001', 'event': event}
        app.dispatch(BoltRequest(body=body | {'team_id': 'TOTHER'}, mode='socket_mode'))
        assert svc.inbox()[0]['revision'] == 1
        app.dispatch(BoltRequest(body=body, mode='socket_mode'))
        assert svc.inbox()[0]['draft'] == 'Check <test>'
        assert web.posts[-1]['thread_ts'] == item['root']
        assert not svc.box.sends
    finally:
        fake.close()


def test_sdk_does_not_log_payloads(db, monkeypatch, caplog):
    service = setup(db)
    monkeypatch.setattr(secrets, 'load', lambda cfg: secrets.Secrets(slack_bot_token='synthetic'))
    monkeypatch.setattr(phone.WebClient, 'auth_test', lambda self: {'team_id': 'TFAKE0001'})
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(1)
        raise TimeoutError('synthetic-private-body')

    monkeypatch.setattr(phone.WebClient, '_perform_urllib_http_request_internal', fail)
    caplog.set_level('DEBUG')
    phone.notify(service, CFG)
    assert attempts
    assert 'synthetic-private-body' not in caplog.text
    assert 'Exact draft' not in caplog.text
