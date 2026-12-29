"""Exercise starts with synthetic SSH results and independent database sessions."""

import json
from datetime import timedelta
from uuid import uuid4

import pytest

from brain_dongle.console import ConsoleService, launch
from brain_dongle.db import connect
from tests.test_console import NOW, OWNER
from tests.test_console_connected import CLIENT, Connected
from tests.test_console_roster import POLICY, TARGET

REPO = '/demo/code/catalog'


class Box(Connected):
    def __init__(self):
        super().__init__()
        self.client = None
        self.calls = []
        self.paths = [REPO]
        self.response = {'status': 'ok', 'agents': [], 'workspaces': [], 'tabs': [], 'panes': []}
        self.interrupt = False

    def existing(self, connected=True):
        self.response = {
            'status': 'ok',
            'agents': [],
            'workspaces': [{'workspace_id': 'w1'}],
            'tabs': [{'workspace_id': 'w1', 'tab_id': 'w1:t2'}],
            'panes': [
                {
                    'workspace_id': 'w1',
                    'tab_id': 'w1:t2',
                    'pane_id': 'w1:p1',
                    'worktree': REPO,
                    'branch': 'topic',
                    'head': 'a' * 40,
                }
            ],
        }
        if connected:
            self.client = CLIENT | {'mode': 'plan', 'worktree': REPO}

    def clients(self, *args, **kwargs):
        return {'status': 'ok', 'clients': [self.client] if self.client else []}

    def launch(self, target, *, action, **kwargs):
        assert target == TARGET
        self.calls.append((action, json.loads(json.dumps(kwargs))))
        if action == 'lookup':
            return {'status': 'ok', 'paths': self.paths}
        assert action == 'apply'
        self.existing()
        assert self.client is not None
        self.client['agent'] = kwargs['plan']['client']
        self.client['launch_id'] = kwargs['request_id']
        if self.interrupt:
            self.interrupt = False
            raise TimeoutError
        return {
            'status': 'ready',
            'head': 'a' * 40,
            'branch': 'topic',
            'workspace': 'w1',
            'pane': 'w1:p1',
            'tabs': ['w1:t2'],
        }


@pytest.fixture
def setup(db):
    peer = Box()
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
    service.enable_clients(key, actor=OWNER, questions=True)
    assert launch.configure(service, key, actor=OWNER, client='Codex')
    return service, key, peer


def start(setup, **kwargs):
    s, k, _ = setup
    return launch.start(
        s, k, **({'actor': OWNER, 'goal': 'Check retries', 'request_id': uuid4(), 'project': 'catalog'} | kwargs)
    )


def test_empty_then_repeat(setup):
    _service, _key, peer = setup
    uid = uuid4()
    assert start(setup, request_id=uid)['status'] == 'received'
    assert [call for call, _ in peer.calls] == ['lookup', 'apply']
    assert 'Check retries' not in repr(peer.calls)
    assert peer.calls[1][1]['plan']['add_tabs'] == ['Work', 'Planner', 'Seshat', 'Watch']
    assert peer.sent[0]['text'] == 'Check retries' and peer.sent[0]['target']['mode'] == 'plan'
    assert start(setup, request_id=uid)['status'] == 'received'
    assert start(setup, request_id=uid, goal='changed')['status'] == 'changed'
    assert len(peer.sent) == 1


def test_existing_client_precedes_default(setup):
    _, _, peer = setup
    peer.existing()
    result = start(setup)
    assert result['status'] == 'received' and result['client'] == 'Claude' and not peer.calls


@pytest.mark.parametrize('change', [{'state': 'working'}, {'state': 'waiting'}, {'mode': 'work'}])
def test_preserve_existing_occupant(setup, change):
    _, _, peer = setup
    peer.existing()
    peer.client.update(change)
    assert start(setup)['status'] != 'received'
    assert not peer.calls and not peer.sent


def test_custom_layout_and_override(setup):
    service, key, peer = setup
    peer.existing(connected=False)
    assert launch.configure(service, key, actor=OWNER, project='catalog', client='Claude')
    assert start(setup)['status'] == 'received'
    assert peer.calls[0][1]['plan']['add_tabs'] == ['Planner']
    assert peer.sent[0]['target']['agent'] == 'Claude'


def test_ambiguous_path_requires_verified_choice(setup):
    _, _, peer = setup
    peer.paths.append('/demo/code/catalog-old')
    assert start(setup)['paths'] == peer.paths
    assert start(setup, checkout='/elsewhere/catalog')['status'] != 'received'
    assert not peer.sent
    assert start(setup, checkout=REPO)['status'] == 'received'


def test_restart_after_timeout(setup):
    _, _, peer = setup
    uid = uuid4()
    peer.interrupt = True
    assert start(setup, request_id=uid)['status'] == 'partial'
    assert not peer.sent
    assert start(setup, request_id=uid)['status'] == 'received'
    assert len(peer.sent) == 1


@pytest.mark.parametrize(
    'args', [{'actor': {}}, {'actor': {'user': 'UOTHER'}}, {'project': '../catalog'}, {'project': 'a;b'}, {'goal': ''}]
)
def test_invalid_input(setup, args):
    _, _, peer = setup
    assert start(setup, **args)['status'] != 'received'
    assert not peer.calls and not peer.sent


def test_revoked_during_setup(setup, monkeypatch):
    service, key, peer = setup
    apply = peer.launch

    def pause(*args, **kwargs):
        result = apply(*args, **kwargs)
        if kwargs['action'] == 'apply':
            service.control_box(key, 'pause')
        return result

    monkeypatch.setattr(peer, 'launch', pause)
    assert start(setup)['status'] != 'received'
    assert not peer.sent


def test_competing_start(setup, cli_env, monkeypatch):
    _, key, peer = setup
    send = peer.launch

    def launch_once(*args, **kwargs):
        if kwargs['action'] == 'apply':
            with connect(cli_env.url) as conn:
                other = ConsoleService(conn, box=peer, now=lambda: NOW)
                assert start((other, key, peer))['status'] == 'busy'
        return send(*args, **kwargs)

    monkeypatch.setattr(peer, 'launch', launch_once)
    assert start(setup)['status'] == 'received'
    assert len(peer.sent) == 1


def test_new_id_reconciles_a_previous_start(setup):
    _, _, peer = setup
    peer.interrupt = True
    first = start(setup)
    assert first['status'] == 'partial'
    second = start(setup)
    assert second['request_id'] == first['request_id']
    assert second['status'] == 'received'
    assert start(setup)['request_id'] == first['request_id']
    assert len(peer.sent) == 1
    assert start(setup, repeat=True)['request_id'] != first['request_id']
    assert len(peer.sent) == 2


def test_retry_after_lost_receipt(setup, monkeypatch):
    _, _, peer = setup

    def uncertain(**request):
        peer.sent.append(request)
        return 'unknown'

    monkeypatch.setattr(peer, 'deliver_connected', uncertain)
    monkeypatch.setattr(peer, 'check_receipt', lambda **kw: 'received', raising=False)
    assert start(setup)['status'] == 'unknown'
    assert start(setup, repeat=True)['status'] == 'received'
    assert len(peer.sent) == 1


def test_disable_retains_clients(setup):
    service, key, peer = setup
    assert not launch.disable(service, key, actor={})
    assert launch.disable(service, key, actor=OWNER)
    assert start(setup)['status'] == 'configure'
    assert service.boxes()[0]['policy']['connected']
    assert not peer.sent


def test_avoid_reviewer(setup):
    service, key, peer = setup
    peer.existing()
    service.conn.execute(
        """insert into console_coverage(box,company,target,provider,account,repo,existing,expires)
        values (%s,'demo',jsonb_build_object('session',%s::text),'github','demo','demo/app',true,%s)""",
        (key, CLIENT['session'], NOW + timedelta(seconds=10)),
    )
    assert start(setup)['status'] == 'busy'
    assert not peer.sent


def test_new_layout_requires_matching_git_head(setup, monkeypatch):
    _, _, peer = setup
    original = peer.launch

    def changed(*args, **kwargs):
        result = original(*args, **kwargs)
        if kwargs['action'] == 'apply':
            result.pop('head', None)
        return result

    monkeypatch.setattr(peer, 'launch', changed)
    assert start(setup)['status'] != 'received'
    assert not peer.sent


@pytest.mark.parametrize('first,second', [(None, REPO), (REPO, None)])
def test_retry_switches_between_box_and_project_without_resend(setup, monkeypatch, first, second):
    _, _, peer = setup

    def unknown(**request):
        peer.sent.append(request)
        return 'unknown'

    monkeypatch.setattr(peer, 'deliver_connected', unknown)
    monkeypatch.setattr(peer, 'check_receipt', lambda **kw: 'received', raising=False)
    initial = start(setup, checkout=first)
    assert initial['status'] == 'unknown'
    retry = start(setup, checkout=second)
    assert retry['request_id'] == initial['request_id']
    assert retry['status'] == 'received'
    assert len(peer.sent) == 1


def test_replacement_after_launch_cannot_get_goal(setup, monkeypatch):
    _, _, peer = setup
    apply = peer.launch

    def replaced(*args, **kwargs):
        result = apply(*args, **kwargs)
        if kwargs['action'] == 'apply':
            peer.client['launch_id'] = str(uuid4())
        return result

    monkeypatch.setattr(peer, 'launch', replaced)
    assert start(setup)['status'] == 'changed'
    assert not peer.sent


def test_unrelated_database_lock_does_not_block_box(setup, cli_env):
    _, key, _ = setup
    with connect(cli_env.url) as other:
        other.execute('select pg_advisory_lock(%s)', (-key,))
        assert start(setup)['status'] == 'received'


def test_unsafe_checkout_is_not_offered_on_receipt(setup):
    _, _, peer = setup
    peer.paths = [REPO, '/demo/code/ghp_' + 'x' * 24 + '-catalog']
    uid = uuid4()
    assert start(setup, request_id=uid) == {'status': 'unknown', 'request_id': str(uid)}
    assert not peer.sent
