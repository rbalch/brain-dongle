"""Exercise the two screens through the SSH boundary, without a network."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from brain_dongle.console import ConsoleService, phone, remote
from brain_dongle.console.ssh import SSHBox
from tests.test_console import OWNER, grant
from tests.test_console_box import BOX, WATCH
from tests.test_console_phone import BOT, CFG, PERSONAL, REVIEW, Web, action


def test_owner_edits_on_phone_then_delivers_once_from_console(db, monkeypatch):
    clock = [datetime.now(UTC)]
    target = BOX | {'agent': 'Claude'}
    web = Web()
    sent = []

    def wire(argv, **opts):
        assert db.info.transaction_status == 0
        assert 'migration' not in ' '.join(argv)
        request = json.loads(opts['input'])
        assert 'personal' not in request
        return SimpleNamespace(stdout=json.dumps(remote.handle(request)))

    def client(program, op, *, payload):
        assert program == 'bdongle-agent'
        if op == 'inspect':
            assert payload == target
            return json.dumps(
                {
                    'target': payload,
                    'protocol': 'bound-question-v1',
                    'kind': 'instruction',
                    'state': 'waiting',
                    'task': 'Upgrade',
                    'extra': 'restricted',
                }
            )
        assert op == 'deliver'
        sent.append(payload)
        return json.dumps({'request_id': payload['request_id'], 'status': 'received'})

    def github(endpoint):
        if '/pulls/' in endpoint:
            repo = {'full_name': target['remote']}
            return {
                'number': 42,
                'merged': False,
                'head': {'repo': repo, 'sha': target['head'], 'ref': 'fix'},
                'base': {'repo': repo},
            }
        return {'total_count': 1, 'check_runs': [{'conclusion': 'failure'}]}

    def slack(method, **kwargs):
        if method == 'auth.test':
            return {'user_id': 'U1', 'team_id': 'T1', 'can_reply': False}
        assert method == 'conversations.replies'
        return {'messages': [{'ts': '123.456', 'text': 'https://github.com/demo/test/pull/42'}]}

    monkeypatch.setattr(remote, 'slack', slack)
    monkeypatch.setattr(remote, 'github', github)
    monkeypatch.setattr(remote, 'run', client)
    monkeypatch.setattr(remote, 'checkout', lambda t: t == target)
    monkeypatch.setattr('subprocess.run', wire)
    monkeypatch.setattr('shutil.which', lambda prog: prog == 'bdongle-agent')
    monkeypatch.setattr(phone, 'WebClient', lambda **opts: web)
    monkeypatch.setattr(phone.secrets, 'load', lambda cfg: SimpleNamespace(slack_bot_token='synthetic'))
    svc = ConsoleService(db, box=SSHBox(), now=lambda: clock[0])
    grant(
        svc,
        target=target,
        thread=WATCH['thread'],
        until=clock[0] + timedelta(hours=1),
        personal=PERSONAL,
        policy=REVIEW | {'agent_write': True},
    )
    for _ in range(2):
        svc.poll()
        phone.notify(svc, CFG)
        clock[0] += timedelta(seconds=61)
    (item,) = svc.inbox()
    (first,) = web.posts
    assert 'restricted' not in str(first) and 'restricted' not in str(item)
    assert phone.edit(
        svc,
        CFG,
        {
            'channel': PERSONAL['channel'],
            'thread_ts': item['root'],
            'ts': '1700000001.000001',
            'text': f'<@{BOT}> edit 1.1 Check the migration.',
            'user': PERSONAL['user'],
        },
        PERSONAL['workspace'],
        BOT,
    )
    svc.poll()
    phone.notify(svc, CFG)
    assert len(web.posts) == 2
    assert not phone.click(svc, CFG, action(first, item), PERSONAL['workspace'], BOT)
    assert not sent
    revised = action(web.posts[-1], svc.detail(item['id']))
    assert revised['message']['ts']
    assert svc.decide(item['id'], 2, 'approve', actor=OWNER)
    assert not phone.click(svc, CFG, revised, PERSONAL['workspace'], BOT)
    (delivery,) = sent
    assert delivery['text'] == 'Check the migration.' and delivery['kind'] == 'instruction'
    assert delivery['target'] == target and svc.detail(item['id'])['state'] == 'received'


def test_terminal_restores_input(cli_env, db):
    import termios

    from tests.test_console import Box
    from tests.test_sr_tag import Terminal

    service = ConsoleService(db, box=Box())
    grant(service, until=datetime.now(UTC) + timedelta(minutes=10))
    service.poll()
    terminal = Terminal(cli_env, command='console', width=48)
    try:
        screen = terminal.read()
        assert 'Inbox' in screen and 'demo/test' in screen
        terminal.step(b'2', 'waiting')
        terminal.step(b'3', 'live')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()
