"""Only an explicit start may boot an empty, verified Herdr session."""

import json
import subprocess
from datetime import timedelta
from types import SimpleNamespace

import pytest

from brain_dongle.console import ConsoleService, launch
from brain_dongle.console import launch_remote as wire
from tests.test_console import NOW, OWNER
from tests.test_console_launch import Box, start
from tests.test_console_roster import POLICY, TARGET


@pytest.mark.parametrize(
    'permission,reason',
    [(False, 'socket'), (True, 'login'), (True, 'invalid'), (True, 'herdr_missing'), (True, 'socket')],
)
def test_startup_needs_permission_and_fresh_read(db, monkeypatch, permission, reason):
    peer = Box()
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
    assert service.enable_clients(key, actor=OWNER, questions=True)
    peer.response = {'status': 'unknown', 'reason': reason}
    assert launch.configure(service, key, actor=OWNER, client='Codex', boot=permission)
    calls = []

    def unavailable(target, *, action, **kwargs):
        assert action == 'boot'
        calls.append(action)
        # Even a successful startup reply cannot replace the next roster read.
        return {'status': 'ok'}

    monkeypatch.setattr(peer, 'launch', unavailable)
    service.read_box(key)
    assert not calls
    assert start((service, key, peer))['status'] == 'unknown'
    assert len(calls) == int(permission and reason == 'socket')
    assert not peer.sent


@pytest.fixture
def stopped(tmp_path, monkeypatch):
    monkeypatch.delenv('HERDR_SESSION', raising=False)
    path = tmp_path / 'herdr.sock'
    entry = {
        'name': 'default',
        'default': True,
        'running': False,
        'session_dir': str(tmp_path),
        'socket_path': str(path),
    }
    status = {
        'socket': str(path),
        'running': False,
        'status': 'not_running',
        'compatible': None,
        'restart_needed': False,
        'session': None,
        'version': None,
        'protocol': None,
        'capabilities': None,
    }
    peer = SimpleNamespace(entry=entry, status=status, processes='ps', version='herdr 0.8.2', started=[], denied=False)

    def run(*args):
        if args[0] == 'ps':
            return peer.processes
        if args[1] == 'session':
            return json.dumps({'sessions': [entry]})
        if args[1] == 'status':
            if peer.denied:
                raise PermissionError
            return json.dumps(status)
        assert args == ('herdr', '--version')
        return peer.version

    def spawn(argv, **kwargs):
        assert argv == ['herdr', 'server'] and kwargs['start_new_session']
        assert kwargs['stdin'] == subprocess.DEVNULL and kwargs['cwd'] == tmp_path
        peer.started.append(argv)
        return SimpleNamespace(poll=lambda: None)

    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setattr(wire, '_run', run)
    monkeypatch.setattr(wire, '_allowed', lambda request: tmp_path)
    monkeypatch.setattr(wire.subprocess, 'Popen', spawn)
    monkeypatch.setattr(wire.time, 'sleep', lambda delay: None)
    return peer


@pytest.mark.parametrize(
    'status',
    [
        {'running': True, 'status': 'running'},
        {'status': 'permission_denied'},
        {'compatible': False},
        {'restart_needed': True},
        {'session': 'other'},
    ],
)
def test_unverified_stopped_state(stopped, status):
    stopped.status.update(status)
    stopped.entry['running'] = status.get('running', False)
    assert wire.launch({'action': 'boot'}) == wire.CHANGED
    assert not stopped.started


def test_status_denied_or_ambiguous(stopped):
    stopped.denied = True
    with pytest.raises(PermissionError):
        wire.launch({'action': 'boot'})
    stopped.denied = False
    stopped.entry['running'] = True
    with pytest.raises(ValueError):
        wire.launch({'action': 'boot'})
    assert not stopped.started


def test_missing_socket_is_insufficient(stopped, tmp_path):
    stopped.processes = 'ps\nherdr'
    assert wire.launch({'action': 'boot'}) == wire.CHANGED
    stopped.processes = 'ps'
    stopped.version = 'herdr 0.7'
    assert wire.launch({'action': 'boot'}) == wire.CHANGED
    stopped.version = 'herdr 0.8.2'
    (tmp_path / 'session.json').write_text('{}')
    assert wire.launch({'action': 'boot'}) == wire.CHANGED
    assert not stopped.started


def test_missing_socket_after_boot_is_unknown(stopped):
    assert wire.launch({'action': 'boot'}) == {'status': 'unknown'}
    assert len(stopped.started) == 1


def test_boot_waits_for_verified_server(stopped, tmp_path, monkeypatch):
    checked = []

    def verify():
        checked.append(True)
        return str(tmp_path / 'herdr.sock'), 'identity'

    monkeypatch.setattr(wire.Path, 'is_socket', lambda path: path == tmp_path / 'herdr.sock')
    monkeypatch.setattr(wire, '_session', verify)
    assert wire.launch({'action': 'boot'}) == {'status': 'ok'}
    assert len(stopped.started) == len(checked) == 1
