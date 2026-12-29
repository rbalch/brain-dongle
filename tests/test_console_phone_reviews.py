"""No personal Slack action can publish a review without a second, exact decision."""

from copy import deepcopy
from dataclasses import replace
from datetime import timedelta

import pytest

from brain_dongle import config, secrets
from brain_dongle.console import NOTICE, ConsoleService, phone
from tests.test_console import NOW, OWNER
from tests.test_console_phone import PERSONAL, REVIEW
from tests.test_console_question_phone import CHANNEL, ROOT, TEAM, USER, Web, request
from tests.test_console_reviews import HEAD, TEXT, Company, proposal
from tests.test_console_roster import TARGET


class Slack(Web):
    def chat_update(self, **kwargs):
        result = super().chat_update(**kwargs)
        self.root.update(blocks=kwargs['blocks'], text=kwargs['text'])
        return result


@pytest.fixture
def setup(db, cli_env, monkeypatch):
    web = Slack()
    cfg = config.Config(database_url=cli_env.url, slack_channel=CHANNEL, slack_allowed_users=(USER,))
    svc = ConsoleService(db, box=Company(), now=lambda: NOW)
    monkeypatch.setattr(secrets, 'load', lambda cfg: secrets.Secrets(slack_bot_token='demo', slack_app_token='app'))
    monkeypatch.setattr(phone, 'WebClient', lambda **kw: web)
    monkeypatch.setattr(phone, 'ConsoleService', lambda *a, **kw: svc)
    return svc, cfg, web


def begin(setup, *, granted=True, mode='review'):
    svc, cfg, _ = setup
    box = svc.register_box(
        target=TARGET, policy=REVIEW | {'phone': mode}, personal=PERSONAL, until=NOW + timedelta(hours=1)
    )
    assert svc.enable_clients(box, actor=OWNER, questions=True)
    if granted:
        svc.conn.execute("""update console_box set policy=policy||'{"phone_posts":true,"phone_since":12}'""")
    assert svc.read_box(box)
    target = {'box': box, **TARGET, **svc.boxes()[0]['roster'][0]}
    key, uid, _ = proposal(svc, svc.box, target)
    phone.notify_questions(svc, cfg, connected_only=True, workspace=TEAM)
    return key, uid


def press(web):
    incoming = request()
    block = deepcopy(web.root['blocks'][-1])
    button = block['elements'][0] | {'block_id': block['block_id']}
    incoming.body = {
        'type': 'block_actions',
        'api_app_id': 'AFAKE',
        'team': {'id': TEAM},
        'user': {'team_id': TEAM, 'id': USER},
        'channel': {'id': CHANNEL},
        'message': deepcopy(web.root),
        'container': {'type': 'message', 'channel_id': CHANNEL, 'message_ts': ROOT},
        'actions': [button],
    }
    return incoming


def accept(setup):
    svc, cfg, web = setup
    key, _ = begin(setup)
    phone.receive(cfg, press(web))
    assert not svc.box.posts
    assert 'Post' in str(web.root)
    return key, press(web)


def test_post_and_followup_require_separate_actions(setup):
    svc, cfg, web = setup
    _, publish = accept(setup)
    assert all(t in str(web.root) for t in ('https://github.com/acme/payments/pull/42', 'acme-dev', HEAD, TEXT))
    late = request(text='Post')
    phone.receive(cfg, late)
    assert not svc.box.posts
    phone.receive(cfg, publish)
    phone.receive(cfg, publish)
    assert len(svc.box.posts) == 1 and svc.box.posts[0]['text'] == TEXT
    assert '#pullrequestreview-123' in str(web.root)
    assert web.edits[-1]['ts'] == ROOT and len(web.posts) == 1
    svc.box.client['state'] = 'idle'
    svc.read_box(svc.boxes()[0]['id'])
    phone.receive(cfg, late)
    follow = request(text='Check again.', ts=f'{NOW.timestamp() + 1:.6f}')
    svc.now = lambda: NOW + timedelta(seconds=2)
    phone.receive(cfg, follow)
    phone.receive(cfg, follow)
    assert [r['text'] for r in svc.box.sent[1:] if r.get('kind') == 'assignment'] == ['Check again.']
    assert len(svc.box.posts) == 1


@pytest.mark.parametrize(
    'change',
    [
        'button',
        'source',
        'app',
        'team',
        'owner',
        'edited',
        'actor',
        'bot',
        'history',
        'member',
        'grant',
        'regranted',
        'label',
        'stale',
        'account',
        'paused',
        'expired',
        'head',
        'unknown',
        'failed',
        'moved',
        'text',
    ],
)
def test_changed_post_cannot_publish(setup, change):
    svc, cfg, web = setup
    key, incoming = accept(setup)
    if change == 'button':
        incoming.body['actions'][0]['value'] = 'different'
    if change == 'source':
        incoming.body['message']['blocks'][1]['text']['text'] = 'different'
    if change == 'app':
        web.root['app_id'] = incoming.body['message']['app_id'] = incoming.body['api_app_id'] = 'AOTHER'
    if change == 'team':
        incoming.body['team']['id'] = 'TOTHER'
    if change == 'owner':
        cfg = replace(cfg, slack_allowed_users=('UOTHER',))
    if change == 'edited':
        web.root['blocks'][1]['text']['text'] = 'changed'
    if change == 'actor':
        incoming.body['user']['id'] = 'UOTHER'
    if change == 'bot':
        web.root['bot_id'] = 'BOTHER'
    if change == 'history':
        web.conversations_history = lambda **kw: {'messages': [web.root], 'has_more': True}
    if change == 'member':
        web.members.append('UOTHER')
    if change == 'regranted':
        svc.conn.execute("""update console_box set policy=policy||'{"phone_since":42}'""")
    if change == 'label':
        incoming.body['actions'][0]['text']['text'] = 'Later'
    if change == 'grant':
        svc.conn.execute("update console_box set policy=policy-'phone_posts'")
    if change == 'stale':
        svc.now = lambda: NOW + timedelta(seconds=61)
    if change == 'account':
        svc.box.source['account'] = 'another'
    if change == 'paused':
        svc.control_feedback(key, 'pause', actor=OWNER)
    if change == 'expired':
        svc.now = lambda: NOW + timedelta(minutes=6)
    if change == 'head':
        svc.box.pulls[0]['head'] = 'c' * 40
        svc.poll_feedback(key)
    if change == 'unknown':
        svc.conn.execute("update console_coverage set status='unknown'")
    if change == 'failed':
        svc.box.lost.add('verify')
    if change == 'moved':
        svc.conn.execute("update console_box set status='unknown'")
    if change == 'text':
        svc.conn.execute("update console_review set draft='different'")
    phone.receive(cfg, incoming)
    assert not svc.box.posts


def test_no_publication_grant_or_alert_only(setup):
    svc, cfg, web = setup
    _, uid = begin(setup, granted=False, mode='alert')
    assert web.posts[0]['text'] == NOTICE and 'blocks' not in web.posts[0]
    assert svc.answer(uid, 1, text='Yes', actor=OWNER)
    phone.notify_questions(svc, cfg)
    assert not web.edits and not svc.box.posts


def test_no_post_controls_without_permission(setup):
    svc, cfg, web = setup
    _, uid = begin(setup, granted=False)
    assert svc.answer(uid, 1, text='Yes', actor=OWNER)
    phone.notify_questions(svc, cfg)
    assert not svc.box.posts and 'Post' not in str(web.edits)


def test_post_receipt_can_arrive_later(setup):
    svc, cfg, web = setup
    key, publish = accept(setup)
    svc.box.lost.update(('post', 'posted'))
    phone.receive(cfg, publish)
    assert 'unknown' in str(web.root).lower()
    assert '#pullrequestreview-' not in str(web.root)
    svc.box.lost.clear()
    svc.poll_feedback(key)
    phone.notify_questions(svc, cfg, connected_only=True, workspace=TEAM)
    assert '#pullrequestreview-123' in str(web.root)
    assert len(svc.box.posts) == 1


@pytest.mark.parametrize('follow', [True, False])
@pytest.mark.parametrize('change', ['owner', 'grant', 'expired'])
def test_recheck_after_phone_claim(setup, monkeypatch, follow, change):
    from brain_dongle.console import phone_reviews

    svc, cfg, _web = setup
    _, event = accept(setup)
    if follow:
        phone.receive(cfg, event)
        svc.box.client['state'] = 'idle'
        svc.read_box(svc.boxes()[0]['id'])
        event = request(text='Check again.', ts=f'{NOW.timestamp() + 1:.6f}')
        svc.now = lambda: NOW + timedelta(seconds=2)
    claim = phone_reviews.claim

    def revoke(*args):
        result = claim(*args)
        if change == 'grant':
            svc.conn.execute("update console_box set policy=policy-'phone_posts'")
        if change == 'owner':
            svc.conn.execute("""update console_box set personal=personal||'{"user":"OTHER"}'""")
        if change == 'expired':
            svc.conn.execute("update console_request set expires=%s where kind='feedback'", (NOW,))
        return result

    monkeypatch.setattr(phone_reviews, 'claim', revoke)
    phone.receive(cfg, event)
    assert len(svc.box.posts) == int(follow)
    assert not [s for s in svc.box.sent[1:] if s.get('kind') == 'assignment']
