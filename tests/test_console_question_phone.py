"""Socket Mode, private channel checks and the shared one-answer claim."""

from datetime import timedelta
from types import SimpleNamespace
from typing import ClassVar

import pytest
from slack_bolt import BoltRequest

from brain_dongle import config, secrets, slackbot
from brain_dongle.console import NOTICE, ConsoleService, phone
from tests.fakeslack import FakeSlack
from tests.test_console import NOW, OWNER
from tests.test_console_phone import BOT, PERSONAL, REVIEW
from tests.test_console_requests import Receiver
from tests.test_console_roster import AGENT, TARGET

ROOT = '1700000000.000001'
TEAM = PERSONAL['workspace']
CHANNEL = PERSONAL['channel']
USER = PERSONAL['user']


class Auth(dict):
    headers: ClassVar = {'x-oauth-scopes': 'groups:history,groups:read,chat:write'}


class Web:
    def __init__(self):
        self.posts = []
        self.edits = []
        self.channel = {
            'id': CHANNEL,
            'is_private': True,
            'is_member': True,
            'is_shared': False,
            'is_ext_shared': False,
            'is_org_shared': False,
            'is_archived': False,
        }
        self.root = {'ts': ROOT, 'user': BOT, 'app_id': 'AFAKE', 'bot_id': 'BFAKE'}
        self.members = [BOT, USER]

    def auth_test(self):
        return Auth(team_id=TEAM, user_id=BOT, bot_id='BFAKE')

    def conversations_info(self, *, channel):
        assert channel == CHANNEL
        return {'channel': self.channel}

    def conversations_members(self, *, channel, limit):
        return {'members': self.members}

    def chat_postMessage(self, **kwargs):
        self.posts.append(kwargs)
        self.root['blocks'] = kwargs.get('blocks', [])
        return {'channel': CHANNEL, 'ts': ROOT}

    def conversations_history(self, **kwargs):
        assert kwargs['latest'] == kwargs['oldest'] == ROOT and kwargs['limit'] == 1
        return {'messages': [self.root]}

    def chat_update(self, **kwargs):
        self.edits.append(kwargs)
        return {'channel': CHANNEL, 'ts': ROOT}


@pytest.fixture
def setup(db, cli_env, monkeypatch):
    web = Web()
    svc = ConsoleService(db, box=Receiver(), now=lambda: NOW)
    cfg = config.Config(database_url=cli_env.url, slack_channel=CHANNEL, slack_allowed_users=(USER,))
    monkeypatch.setattr(secrets, 'load', lambda cfg: secrets.Secrets(slack_bot_token='demo', slack_app_token='app'))
    monkeypatch.setattr(phone, 'WebClient', lambda **kw: web)
    monkeypatch.setattr(phone, 'ConsoleService', lambda *a, **kw: svc)
    return svc, cfg, web


def ask(setup, *, policy=REVIEW, free=True):
    svc, cfg, _ = setup
    end = NOW + timedelta(minutes=10)
    key = svc.register_box(
        target=TARGET, policy=policy | {'agent_write': True, 'questions': True}, personal=PERSONAL, until=end
    )
    agent = AGENT | {'account': 'demo', 'can_answer': True, 'can_assign': False}
    svc.refresh_box(key, [agent])
    target = {'box': key, **TARGET, **agent, 'question': 'q1'}
    item = svc.question(target=target, text='Use <@private>?', choices=['Yes', 'No'], free_reply=free, until=end)
    phone.notify(svc, cfg)
    return item


def request(**changes):
    event = {
        'type': 'message',
        'channel_type': 'group',
        'channel': CHANNEL,
        'team': TEAM,
        'user': USER,
        'thread_ts': ROOT,
        'ts': '1700000001.000001',
        'text': 'Use A &amp; B.',
    } | changes
    body = {'type': 'event_callback', 'api_app_id': 'AFAKE', 'team_id': TEAM, 'event': event}
    auth = SimpleNamespace(team_id=TEAM, bot_user_id=BOT)
    return SimpleNamespace(mode='socket_mode', context=SimpleNamespace(authorize_result=auth), body=body)


def test_question_sent_once_and_answered_once(setup):
    svc, cfg, web = setup
    item = ask(setup)
    phone.notify(svc, cfg)
    assert len(web.posts) == 1 and '<@private>' not in str(web.posts)
    phone.receive(cfg, request())
    phone.receive(cfg, request())
    assert [r['text'] for r in svc.box.sent] == ['Use A & B.']
    assert not svc.answer(item['id'], 1, actor=OWNER, text='Again')
    assert web.edits and not web.edits[0]['blocks']


@pytest.mark.parametrize(
    'change',
    [
        {'user': 'another'},
        {'bot_id': 'BOTHER'},
        {'subtype': 'message_changed'},
        {'edited': {}},
        {'files': [{}]},
        {'attachments': [{}]},
        {'channel': 'another'},
        {'channel_type': 'channel'},
        {'thread_ts': '1700000000.000002'},
        {'ts': ROOT},
        {'team': 'TOTHER'},
        {'text': '<@bot> edit 1.1 hello'},
    ],
)
def test_ignore_unrelated(setup, change):
    svc, cfg, _ = setup
    ask(setup)
    phone.receive(cfg, request(**change))
    assert not svc.box.sent


@pytest.mark.parametrize('what', ['shared', 'public', 'audience', 'bot', 'mode', 'expired', 'old', 'disabled', 'scope'])
def test_recheck_prompt(setup, what):
    svc, cfg, web = setup
    ask(setup, free=what != 'disabled')
    incoming = request(text='Yes')
    if what == 'shared':
        web.channel['is_shared'] = True
    if what == 'public':
        web.channel['is_private'] = False
    if what == 'audience':
        web.members.append('UOTHER')
    if what == 'bot':
        web.root['user'] = 'UOTHER'
    if what == 'old':
        web.root['blocks'] = []
    if what == 'mode':
        incoming.mode = 'http'
    if what == 'expired':
        svc.now = lambda: NOW + timedelta(minutes=12)
    if what == 'scope':
        web.auth_test = lambda: SimpleNamespace(headers={})
    phone.receive(cfg, incoming)
    assert not svc.box.sent


@pytest.mark.parametrize('policy', [{'phone': 'alert'}, {'audience': False}, {'archive': False}])
def test_generic_notice_cannot_answer(setup, policy):
    svc, cfg, web = setup
    ask(setup, policy=REVIEW | policy)
    assert web.posts[0]['text'] == NOTICE and 'blocks' not in web.posts[0]
    phone.receive(cfg, request())
    assert not svc.box.sent


@pytest.mark.parametrize('kind', ['button', 'message'])
def test_bolt_dispatch(setup, kind, monkeypatch):
    svc, cfg, web = setup
    ask(setup, free=kind == 'message')
    fake = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url)
    try:
        app = slackbot.build_app(cfg, 'xoxb-synthetic', verify=False)
        body = request().body
        if kind == 'button':
            block = web.root['blocks'][-1]
            button = block['elements'][1] | {'block_id': block['block_id']}
            body = {
                'type': 'block_actions',
                'api_app_id': 'AFAKE',
                'team': {'id': TEAM},
                'channel': {'id': CHANNEL},
                'user': {'team_id': TEAM, 'id': USER},
                'message': web.root,
                'container': {'type': 'message', 'channel_id': CHANNEL, 'message_ts': ROOT},
                'actions': [button],
            }
            for change in ({'value': 'forged'}, {'block_id': 'forged'}, {'action_id': 'console_question_0'}):
                app.dispatch(BoltRequest(body=body | {'actions': [button | change]}, mode='socket_mode'))
                assert not svc.box.sent
        assert app.dispatch(BoltRequest(body=body, mode='socket_mode')).status == 200
        assert [r['text'] for r in svc.box.sent] == ['No' if kind == 'button' else 'Use A & B.']
    finally:
        fake.close()


def test_mutated_prompt_text(setup):
    svc, cfg, web = setup
    ask(setup)
    web.root['blocks'][1]['text']['text'] = 'Different question'
    phone.receive(cfg, request())
    assert not svc.box.sent


def test_private_membership_before_send(setup):
    _, _, web = setup
    web.members.append('UOTHER')
    ask(setup)
    assert not web.posts


def test_unknown_post_never_retried(setup, monkeypatch):
    svc, cfg, web = setup

    def lost(**kwargs):
        web.posts.append(kwargs)
        raise TimeoutError

    monkeypatch.setattr(web, 'chat_postMessage', lost)
    ask(setup)
    phone.notify(svc, cfg)
    assert len(web.posts) == 1
    assert not svc.questions()[0]['prompt']


@pytest.mark.parametrize('users', [(), ('OTHER',), (USER, 'OTHER')])
def test_owner_change_disables_old_question(setup, users):
    from dataclasses import replace

    svc, cfg, _web = setup
    ask(setup)
    phone.receive(replace(cfg, slack_allowed_users=users), request())
    assert not svc.box.sent


def test_outcome_cannot_move_to_another_channel(setup):
    svc, cfg, web = setup
    item = ask(setup)
    assert svc.answer(item['id'], 1, actor=OWNER, text='Yes')
    svc.conn.execute("""update console_request set prompt=prompt||'{"channel":"COTHER"}'""")
    phone.notify_questions(svc, cfg)
    assert not web.edits
