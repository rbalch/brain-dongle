"""A top-level owner message can start a plan. No other event can."""

from dataclasses import replace
from unittest.mock import Mock

import pytest

from brain_dongle.console import phone
from tests.test_console import NOW
from tests.test_console_question_phone import USER, ask, request, setup  # noqa: F401


@pytest.fixture
def start_case(setup, monkeypatch):  # noqa: F811
    service, cfg, web = setup
    ask(setup)
    cfg = replace(cfg, slack_allowed_users=(USER,))
    service.conn.execute("""update console_box set policy=policy||'{"connected":true,"phone_since":0}'""")
    launch = Mock(return_value={'status': 'received'})
    monkeypatch.setattr(phone, 'start_plan', launch, raising=False)
    event = request(ts=f'{NOW.timestamp():.6f}', text='start acme-dev catalog Update prices &amp; tests')
    item = event.body['event']
    item.pop('thread_ts')
    web.conversations_history = lambda **kw: {'messages': [dict(item)]}
    return service, cfg, web, event, launch


def test_top_level_start_once(start_case):
    svc, cfg, web, event, launch = start_case
    for _ in range(2):
        phone.receive(cfg, event)
    launch.assert_called_once()
    assert launch.call_args.kwargs['actor'] == svc.boxes()[0]['personal']
    assert launch.call_args.kwargs['goal'] == 'Update prices & tests'
    assert launch.call_args.kwargs['project'] == 'catalog'
    assert len(web.posts) == 2 and 'received' in web.posts[-1]['text']


@pytest.mark.parametrize(
    'change',
    [
        {'user': 'other'},
        {'team': 'other'},
        {'bot_id': 'bot'},
        {'subtype': 'edit'},
        {'thread_ts': '1700000000.000000'},
        {'edited': {}},
        {'files': []},
        {'channel_type': 'im'},
        {'text': 'start fake catalog Update'},
        {'ts': '1700000000.000000'},
        {'text': 'start acme-dev ../test Update'},
        {'text': 'start acme-dev catalog'},
        {'text': 'please start acme-dev app go'},
    ],
)
def test_no_implicit_start(start_case, change):
    _, cfg, _, event, launch = start_case
    event.body['event'].update(change)
    phone.receive(cfg, event)
    launch.assert_not_called()


@pytest.mark.parametrize('change', ['shared', 'changed', 'alert', 'disabled', 'renewed', 'http'])
def test_start_rechecks_authority(start_case, change):
    svc, cfg, web, event, launch = start_case
    if change == 'shared':
        web.channel['is_shared'] = True
    if change == 'changed':
        web.conversations_history = lambda **kw: {'messages': [event.body['event'] | {'text': 'different'}]}
    if change == 'alert':
        svc.conn.execute("""update console_box set policy=policy||'{"phone":"alert"}'""")
    if change == 'disabled':
        svc.conn.execute("""update console_box set state='paused'""")
    if change == 'renewed':
        svc.conn.execute("""update console_box set policy=policy||'{"phone_since":9999999999}'""")
    if change == 'http':
        event.mode = 'http'
    phone.receive(cfg, event)
    launch.assert_not_called()
