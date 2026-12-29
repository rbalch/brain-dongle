"""A verified session can keep working through a deliberate billing switch."""

from datetime import timedelta
from uuid import uuid4

import pytest

from brain_dongle.console import ConsoleService
from tests.test_console import NOW, OWNER
from tests.test_console_roster import AGENT, POLICY, TARGET, Peer

CLIENT = {
    'session': AGENT['session'],
    'agent': 'Claude',
    'pane_id': AGENT['pane_id'],
    'herdr_session': 'default',
    'state': 'idle',
    'mode': 'work',
    'connection': 'ccebbe88-84f3-4cc4-9236-881a512a3492',
    'worktree': '/demo/app',
}


class Connected(Peer):
    def __init__(self):
        super().__init__()
        self.client = CLIENT.copy()
        self.response = {
            'status': 'ok',
            'agents': [],
            'workspaces': [{'workspace_id': 'w1'}],
            'tabs': [{'workspace_id': 'w1', 'tab_id': 'w1:t2'}],
            'panes': [{'workspace_id': 'w1', 'pane_id': 'w1:p1', 'tab_id': 'w1:t2', 'worktree': '/demo/app'}],
        }
        self.sent = []

    def clients(self, *args, **kwargs):
        return {'status': 'ok', 'clients': [self.client]}

    def deliver_connected(self, **request):
        self.sent.append(request)
        return 'received'


@pytest.fixture
def session(db):
    peer = Connected()
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
    service.enable_clients(key, actor=OWNER, history=True, questions=True, updates=True)
    assert service.read_box(key)
    row = service.boxes()[0]
    return service, peer, key, {'box': key, **TARGET, **row['roster'][0]}


@pytest.mark.parametrize('billing', [None, 'different'])
def test_billing_warning_never_blocks_delivery(session, billing):
    service, peer, key, target = session
    assert target['billing_warning']
    peer.client['billing'] = billing
    service.read_box(key)
    assert service.assign(target=target, text='Check retries', actor=OWNER)
    assert peer.sent[0]['target']['connection'] == CLIENT['connection']


@pytest.mark.parametrize(
    'change',
    [
        {'session': str(uuid4())},
        {'connection': str(uuid4())},
        {'worktree': '/other'},
        {'pane_id': 'w1:p3'},
        {'agent': 'Codex'},
    ],
)
def test_replacement_stops_delivery(session, change):
    service, peer, key, target = session
    peer.client.update(change)
    service.read_box(key)
    assert not service.assign(target=target, text='Check retries', actor=OWNER)
    assert not peer.sent


def test_poll_tracks_one_question_and_cancellation(session):
    service, peer, key, _target = session
    peer.client.update(
        state='waiting',
        prompt={
            'text': 'Reuse the table?',
            'question': str(uuid4()),
            'kind': 'answer',
            'deadline': NOW.timestamp() + 180,
            'revision': 1,
            'choices': ['Yes', 'No'],
            'free_reply': True,
        },
    )
    service.read_box(key)
    service.read_box(key)
    [item] = service.questions()
    assert item['body']['text'] == 'Reuse the table?'
    peer.client.pop('prompt')
    peer.client['state'] = 'working'
    service.read_box(key)
    assert not service.questions()
    assert not service.answer(item['id'], 1, actor=OWNER, text='Stale')


def test_install_and_undo_only_our_files(monkeypatch, tmp_path):
    import getpass
    import time

    from brain_dongle.console import install

    monkeypatch.setenv('HOME', str(tmp_path))
    target = TARGET | {'user': getpass.getuser()}
    request = {
        'target': target,
        'op': 'install',
        'deadline': time.time() + 120,
        'sources': {'client.py': 'example', 'bridge.py': 'bridge'},
        'questions': True,
        'updates': False,
    }
    folder = tmp_path / '.local/share/brain-dongle/console'
    assert install.handle(request) == {'status': 'ok'}
    assert install.handle(request) == {'status': 'ok'}
    assert (folder / 'grant.json').stat().st_mode & 0o777 == 0o600
    (folder / 'other').write_text('keep')
    (folder / 'client.py').write_text('modified')
    assert install.handle(request)['status'] == 'changed'
    assert install.handle(request | {'op': 'uninstall'})['status'] == 'changed'
    assert (folder / 'client.py').read_text() == 'modified'
    (folder / 'client.py').write_text('example')
    assert install.handle(request | {'op': 'uninstall'}) == {'status': 'ok'}
    assert not (folder / 'client.py').exists() and not (folder / 'grant.json').exists()
    assert (folder / 'other').read_text() == 'keep'


def test_install_requires_review_and_separate_undo(cli_env, monkeypatch, db):
    from datetime import UTC, datetime
    from unittest.mock import Mock

    from brain_dongle import cli

    peer = Connected()
    installer = Mock(return_value=True)
    monkeypatch.setattr(peer, 'install_clients', installer, raising=False)
    monkeypatch.setattr('brain_dongle.commands.console.SSHBox', lambda: peer)
    service = ConsoleService(db, box=peer)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=datetime.now(UTC) + timedelta(hours=1))
    answers = iter(['no', 'approve', 'approve'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    args = ['console', 'connect', str(key)]
    assert cli.main(args) == 0
    assert not installer.called
    assert cli.main(args) == 0
    assert service.boxes()[0]['policy']['connected']
    assert cli.main([*args, '--undo']) == 0
    assert installer.call_args.kwargs['remove']
    assert not service.boxes()[0]['policy'].get('connected')


def test_review_phone_scope_before_checking_access(session, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from brain_dongle.commands.console import setup_phone
    from tests.test_console import PERSONAL

    service, _peer, key, _target = session
    config = SimpleNamespace(slack_channel=PERSONAL['channel'], slack_allowed_users=(PERSONAL['user'],))
    check = Mock(return_value=PERSONAL)
    monkeypatch.setattr('brain_dongle.commands.console.phone_destination', check)
    answers = iter(['no', 'approve'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    assert setup_phone(service, config, key, 'review') == 0
    assert not check.called and service.boxes()[0]['policy']['phone'] == 'off'
    assert setup_phone(service, config, key, 'review') == 0
    row = service.boxes()[0]
    assert row['personal'] == PERSONAL and row['policy']['archive'] and row['policy']['audience']
    assert setup_phone(service, config, key, 'off') == 0
    assert service.boxes()[0]['policy']['phone'] == 'off'


@pytest.mark.parametrize('undo', [False, True])
def test_revoke_during_client_review(session, monkeypatch, undo):
    from types import SimpleNamespace

    from brain_dongle.commands.console import connect_clients

    service, peer, key, _target = session

    def revoke(prompt):
        service.revoke(TARGET['company'])
        return 'approve'

    monkeypatch.setattr('builtins.input', revoke)
    monkeypatch.setattr(peer, 'install_clients', lambda *a, **kw: pytest.fail('accessed revoked box'), raising=False)
    assert connect_clients(service, SimpleNamespace(id=key, undo=undo)) == 1
    assert not service.boxes()


@pytest.mark.parametrize(
    'change',
    [
        {'free_reply': False},
        {'choices': ['Yes', 'Later']},
        {'kind': 'feedback'},
        {'text': 'Other?'},
        {'deadline': NOW.timestamp() + 150},
        {'revision': True},
    ],
)
def test_reject_changed_prompt_with_same_id(session, change):
    service, peer, key, _target = session
    peer.client.update(
        state='waiting',
        prompt={
            'text': 'Reuse the table?',
            'question': str(uuid4()),
            'kind': 'answer',
            'deadline': NOW.timestamp() + 180,
            'revision': 1,
            'choices': ['Yes', 'No'],
            'free_reply': True,
        },
    )
    service.read_box(key)
    [item] = service.questions()
    peer.client['prompt'].update(change)
    service.read_box(key)
    assert not service.questions()
    assert not service.answer(item['id'], 1, actor=OWNER, text='Yes')
    assert not peer.sent


def test_only_unique_owner_records_new_activity(session):
    service, peer, key, target = session
    job = service.track(target=target, goal='Find duplicate charges')
    peer.client.update(state='working', update='Running checks', updated=NOW.timestamp() + 1)
    service.read_box(key)
    service.read_box(key)
    row = service.boxes()[0]
    assert row['layout']['panes'][0]['update'] == 'Running checks'
    assert 'update' not in row['roster'][0]
    peer.client.update(
        state='waiting',
        prompt={
            'text': 'Use retries?',
            'question': str(uuid4()),
            'kind': 'answer',
            'revision': 1,
            'deadline': NOW.timestamp() + 30,
        },
    )
    service.read_box(key)
    [item] = service.questions()
    assert item['job'] == job
    assert service.answer(item['id'], 1, actor=OWNER, text='Yes')
    assert [e['kind'] for e in service.jobs()[0]['events']] == ['goal', 'progress', 'question', 'answer']


def test_reconnected_session_cannot_write_prior_job(session):
    service, peer, key, target = session
    job = service.track(target=target, goal='Keep separate')
    peer.client.update(connection=str(uuid4()))
    service.read_box(key)
    new = {'box': key, **TARGET, **service.boxes()[0]['roster'][0]}
    assert not service.progress(job, target=new, text='From different connection')


def test_tracking_does_not_import_existing_update_despite_clock_skew(session):
    service, peer, key, target = session
    peer.client.update(update='Before tracking', updated=NOW.timestamp() + 60)
    service.read_box(key)
    assert service.track(target=target, goal='New work')
    service.read_box(key)
    assert [e['kind'] for e in service.jobs()[0]['events']] == ['goal']


def test_manual_login_follows_connected_agent_only(session, monkeypatch):
    from unittest.mock import Mock

    service, peer, key, target = session
    login = Mock(return_value=0)
    monkeypatch.setattr(peer, 'login', login, raising=False)
    assert service.open_agent(key, target)
    peer.client.update(connection=str(uuid4()))
    assert not service.open_agent(key, target)
    login.assert_called_once()


def test_phone_setup_calls_out_missing_live_poller(session, monkeypatch, capsys):
    from types import SimpleNamespace

    from brain_dongle.commands.console import setup_phone
    from tests.test_console import PERSONAL

    service, _peer, key, _target = session
    cfg = SimpleNamespace(slack_channel=PERSONAL['channel'], slack_allowed_users=(PERSONAL['user'],))
    monkeypatch.setattr('brain_dongle.commands.console.phone_destination', lambda cfg: PERSONAL)
    monkeypatch.setattr('builtins.input', lambda prompt: 'approve')
    assert setup_phone(service, cfg, key, 'review') == 0
    assert 'No recent poll' in capsys.readouterr().out


def test_private_post_action_requires_separate_scope(session, monkeypatch):
    from types import SimpleNamespace

    from brain_dongle.commands.console import setup_phone
    from tests.test_console import PERSONAL

    service, _peer, key, _target = session
    cfg = SimpleNamespace(slack_channel=PERSONAL['channel'], slack_allowed_users=(PERSONAL['user'],))
    monkeypatch.setattr('brain_dongle.commands.console.phone_destination', lambda cfg: PERSONAL)
    monkeypatch.setattr('builtins.input', lambda prompt: 'approve')
    for mode, enabled in [('review', False), ('posts', True), ('alert', False), ('off', False)]:
        assert setup_phone(service, cfg, key, mode) == 0
        policy = service.boxes()[0]['policy']
        assert policy.get('phone_posts') is enabled
        assert policy['phone'] == ('review' if enabled else mode)


def test_labels_require_explicit_connected_setup(cli_env, monkeypatch, db):
    from datetime import UTC, datetime

    from brain_dongle import cli

    peer = Connected()
    peer.response['workspaces'][0]['label'] = 'Payments'
    monkeypatch.setattr(peer, 'install_clients', lambda *a, **kw: True, raising=False)
    monkeypatch.setattr('brain_dongle.commands.console.SSHBox', lambda: peer)
    service = ConsoleService(db, box=peer)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=datetime.now(UTC) + timedelta(hours=1))
    service.read_box(key)
    assert 'Payments' not in str(service.boxes())
    monkeypatch.setattr('builtins.input', lambda prompt: 'approve')
    assert cli.main(['console', 'connect', str(key), '--labels']) == 0
    service.read_box(key)
    assert service.boxes()[0]['layout']['workspaces'][0]['label'] == 'Payments'


@pytest.mark.parametrize('kind', ['answer', 'feedback', 'choice', 'update'])
def test_private_client_content_stays_off_console(session, kind):
    service, peer, key, _ = session
    private = 'Authorization: Bearer example-synthetic-token'
    prompt = {
        'text': 'Choose' if kind == 'choice' else private,
        'question': str(uuid4()),
        'kind': 'feedback' if kind == 'feedback' else 'answer',
        'revision': 1,
        'deadline': NOW.timestamp() + 60,
    }
    if kind == 'choice':
        prompt['choices'] = [private]
    if kind == 'update':
        peer.client.update(update=private, updated=NOW.timestamp())
    else:
        peer.client.update(state='waiting', prompt=prompt)
    service.read_box(key)
    assert private not in str(service.boxes())
    assert not service.questions()
    assert private not in str(service.rows('select * from console_request'))
