"""No network, SSH config, known hosts or personal database."""

import json
import subprocess
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain_dongle import cli
from brain_dongle.console import ConsoleService
from brain_dongle.console.ssh import SSHBox
from tests.test_console import NOW, grant
from tests.test_console_box import BOX, PIN

ENDPOINT = {'alias': 'acme-dev', 'user': 'worker', 'port': 2222, 'host': 'acme.invalid'}
TARGET = ENDPOINT | {'host_id': PIN, 'company': 'acme'}
POLICY = {'display': 'status', 'retain': 'status', 'model': False, 'phone': 'off'}
AGENT = {
    'agent': 'Claude',
    'state': 'working',
    'herdr_session': 'default',
    'workspace_id': 'w1',
    'tab_id': 'w1:t2',
    'pane_id': 'w1:p1',
    'session': '496a4cdc-69e1-4893-91ac-b685e27e0181',
}


def add(service, target=TARGET):
    return service.register_box(target=target, policy=POLICY, personal={}, until=NOW + timedelta(days=1))


class Peer:
    def __init__(self):
        self.reads = []
        self.response: dict = {'status': 'ok', 'agents': [AGENT]}
        self.endpoint = ENDPOINT

    def resolve(self, alias):
        return self.endpoint

    def verify_host(self, target):
        return target | {'host_id': PIN}

    def roster(self, target, **options):
        self.reads.append(target)
        return self.response


def test_setup_repeat_and_pause(db, cli_env, monkeypatch, capsys):
    peer = Peer()
    monkeypatch.setattr('brain_dongle.commands.console.SSHBox', lambda: peer)
    answers = iter(['acme', 'no', 'acme', 'approve'])
    monkeypatch.setattr('builtins.input', lambda prompt: next(answers))
    args = ['console', 'setup', 'acme-dev']
    assert cli.main(args) == 0
    assert not peer.reads and not db.execute('select * from console_box').fetchall()
    assert cli.main(args) == 0
    out = capsys.readouterr().out
    assert 'acme.invalid' in out and '2222' in out and 'Claude' in out
    assert cli.main(args) == 0
    assert peer.reads == [TARGET, TARGET]
    assert cli.main(['console', 'pause', '--box', '1']) == 0
    assert cli.main(['console', 'poll']) == 0
    assert len(peer.reads) == 2
    assert cli.main(['console', 'resume', '--box', '1']) == 0
    assert peer.reads == [TARGET] * 3
    assert cli.main(['console', 'cancel', '--box', '1']) == 0
    assert not db.execute('select * from console_box').fetchall()


@pytest.mark.parametrize('path', ['missing.toml', './missing', 'folder/missing', '-oProxyCommand=foo', 'a b', 'a;b'])
def test_no_alias_fallback(cli_env, path, monkeypatch):
    monkeypatch.setattr('subprocess.run', lambda *a, **kw: pytest.fail('unexpected ssh'))
    assert cli.main(['console', 'setup', '--', path]) == 1


@pytest.mark.parametrize('watch_first', [True, False])
def test_key_and_user_conflict_across_stores(db, watch_first):
    service = ConsoleService(db, box=Peer(), now=lambda: NOW)
    if watch_first:
        grant(service, target=BOX)
        with pytest.raises(ValueError):
            add(service)
    else:
        add(service)
        with pytest.raises(ValueError):
            grant(service, target=BOX)
    service.revoke('acme' if not watch_first else 'demo')
    assert not service.watches() and not service.boxes()


def test_late_read_and_expiry(db):
    peer = Peer()
    clock = [NOW]
    service = ConsoleService(db, box=peer, now=lambda: clock[0])
    key = add(service)
    service.read_box(key)
    assert len(service.boxes()[0]['roster']) == 1
    peer.response = {'status': 'unknown', 'reason': 'socket'}
    service.read_box(key)
    box = service.boxes()[0]
    assert box['last_success'] == NOW and not box['roster'] and box['status'] == 'unknown'

    def late(*a, **kw):
        service.control_box(key, 'pause')
        return {'status': 'ok', 'agents': [AGENT]}

    peer.roster = late
    service.read_box(key)
    assert service.boxes()[0]['state'] == 'paused' and not service.boxes()[0]['roster']
    clock[0] += timedelta(days=1)
    assert not service.boxes() and not db.execute('select * from console_box').fetchall()


@pytest.mark.parametrize('field,value', [('port', 22), ('host', 'new.invalid'), ('user', 'other')])
def test_alias_change_stops_access(monkeypatch, field, value):
    monkeypatch.setattr(SSHBox, 'resolve', lambda self, alias: ENDPOINT | {field: value})
    monkeypatch.setattr('subprocess.run', lambda *a, **kw: pytest.fail('unexpected ssh'))
    with pytest.raises(ValueError):
        SSHBox().roster(TARGET, deadline=4102444800)


def test_strict_ssh(monkeypatch):
    def run(argv, **kw):
        assert 'ControlPath=none' in argv and 'ClearAllForwardings=yes' in argv
        assert 'StrictHostKeyChecking=yes' in argv and 'RemoteCommand=none' in argv
        if '-G' in argv:
            return SimpleNamespace(stdout='hostname acme.invalid\nport 2222\nuser worker\n')
        callback = next(s for s in argv if s.startswith('KnownHostsCommand='))
        assert '%K' in callback and '%t' in callback and '%I' in callback
        if argv[-1] == 'id -un':
            Path(callback.split(' ')[3], 'observed').write_text(PIN)
            return SimpleNamespace(stdout='worker\n')
        assert json.loads(kw['input'])['op'] == 'roster'
        raise subprocess.CalledProcessError(255, argv)

    monkeypatch.setattr('subprocess.run', run)
    peer = SSHBox()
    assert peer.verify_host(ENDPOINT) == ENDPOINT | {'host_id': PIN}
    with pytest.raises(subprocess.CalledProcessError):
        peer.roster(TARGET, deadline=4102444800)


@pytest.mark.parametrize(
    'change', [{'host_id': 'ssh-ed25519 ' + 'B' * 68}, {'host': 'else.invalid'}, {'port': 22}, {'user': 'other'}]
)
def test_known_hosts_callback_refuses_changes(change, tmp_path):
    from brain_dongle.console.host_key import observe

    (tmp_path / 'endpoint').write_text(json.dumps(TARGET))

    def check(target):
        observe(tmp_path, 'HOSTNAME', target['host'], str(target['port']), target['user'], *target['host_id'].split())

    with pytest.raises(ValueError):
        check(TARGET | change)
    assert not (tmp_path / 'observed').exists()
    check(TARGET)
    assert (tmp_path / 'observed').read_text() == PIN


def test_no_localhost_exemption_or_private_env(monkeypatch):
    monkeypatch.setenv('SYNTHETIC_TOKEN', 'secret')

    def resolve(argv, **kw):
        assert 'NoHostAuthenticationForLocalhost=no' in argv
        assert 'SetEnv=LANG=C.UTF-8' in argv
        assert 'SYNTHETIC_TOKEN' not in kw['env']
        return SimpleNamespace(stdout='hostname acme.invalid\nport 2222\nuser worker\n')

    monkeypatch.setattr('subprocess.run', resolve)
    assert SSHBox().resolve('acme-dev') == ENDPOINT


@pytest.mark.parametrize('aborted', [True, False])
def test_stale_roster_never_counts(db, aborted):
    clock = [NOW]
    service = ConsoleService(db, box=Peer(), now=lambda: clock[0])
    key = add(service)
    service.read_box(key)
    if aborted:
        service._claim_read(key, False)
    else:
        clock[0] += timedelta(minutes=2)
    row = service.boxes()[0]
    assert row['status'] != 'ok' and not row['roster'] and row['last_success'] == NOW


@pytest.mark.parametrize('status', ['moved', 'replaced', 'malformed', 'revoked', 'offline'])
def test_verified_manual_login(db, status):
    class Login(Peer):
        def __init__(self):
            super().__init__()
            self.logins = []

        def locate(self, target, identity, deadline):
            if status == 'revoked':
                service.revoke('acme')
            if status == 'offline':
                raise OSError
            if status == 'malformed':
                return {'status': 'ok'}
            if status == 'replaced':
                return {'status': 'ok', 'location': AGENT | {'session': 'other'}}
            return {'status': 'ok', 'location': AGENT | {'pane_id': 'w1:p2'}}

        def login(self, target, *, deadline):
            self.logins.append(target)
            return 0

    peer = Login()
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = add(service)
    service.read_box(key)
    assert service.open_agent(key, AGENT) == (status == 'moved')
    assert peer.logins == ([TARGET] if status == 'moved' else [])


def test_remote_cannot_enable_client_or_store_extra_data(db):
    peer = Peer()
    peer.response = {'status': 'ok', 'agents': [AGENT | {'account': 'private', 'can_assign': True, 'token': 'private'}]}
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = add(service)
    service.read_box(key)
    assert service.boxes()[0]['roster'] == [AGENT]
    assert 'private' not in str(db.execute('select * from console_box').fetchall())


def test_revoke_both_stores(db):
    service = ConsoleService(db, box=Peer(), now=lambda: NOW)
    grant(service, target=BOX | {'company': 'acme'})
    add(service)
    service.revoke('acme')
    assert not service.watches() and not service.boxes()
