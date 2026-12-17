"""Acceptance tests for an approval sent over a verified synthetic tailnet."""

import json
import socket
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, config, server
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import REQUEST, TOKEN
from tests.test_fl_transport import prediction

pytest_plugins = ['tests.test_cr_observations']


@pytest.fixture
def tailnet(monkeypatch: pytest.MonkeyPatch, fake: FakeSystemOne) -> dict[str, Any]:
    state: dict[str, Any] = {
        'address': '100.100.100.42',
        'peer': 'synthetic-peer-a',
        'route': 'tailscale0',
        'name': 'model.test.',
        'calls': [],
        'bound': set(),
        'connections': [],
        'daemon': True,
        'online': True,
        'timeout': False,
        'dns_switch': False,
        'lose_route_on_bind': False,
    }
    resolve = socket.getaddrinfo
    connect = socket.socket.connect
    setsockopt = socket.socket.setsockopt
    port = urlsplit(fake.url).port
    assert port is not None

    def fake_run(args: Any, *a: Any, **kw: Any) -> subprocess.CompletedProcess[str]:
        command = list(args)
        state['calls'].append(command)
        if 'tailscale' in str(command[0]) and 'status' in command:
            if state['timeout']:
                raise subprocess.TimeoutExpired(command, kw.get('timeout', 1))
            if not state['daemon']:
                raise FileNotFoundError('synthetic daemon missing')
            status = {
                'Peer': {
                    'key': {
                        'ID': state['peer'],
                        'DNSName': state['name'],
                        'HostName': 'model',
                        'TailscaleIPs': [state['address']],
                        'Online': state['online'],
                    }
                }
            }
            return subprocess.CompletedProcess(command, 0, json.dumps(status), '')
        if 'ip' in str(command[0]) and 'route' in command:
            return subprocess.CompletedProcess(command, 0, json.dumps([{'dev': state['route']}]), '')
        raise AssertionError(f'unexpected command {command}')

    def fake_resolve(host: Any, requested_port: Any, *a: Any, **kw: Any) -> list:
        if host in ('model', 'model.test', b'model', b'model.test'):
            address = state['address']
            family = socket.AF_INET6 if ':' in address else socket.AF_INET
            dest = (
                (address, int(str(requested_port)), 0, 0)
                if family == socket.AF_INET6
                else (address, int(str(requested_port)))
            )
            if state['dns_switch']:
                state['address'] = '100.100.100.99'
            return [(family, socket.SOCK_STREAM, 6, '', dest)]
        return resolve(host, requested_port, *a, **kw)

    def fake_setsockopt(sock: socket.socket, level: int, option: int, value: Any, *a: Any) -> None:
        if level == socket.SOL_SOCKET and option == socket.SO_BINDTODEVICE:
            assert value.rstrip(b'\0') == b'tailscale0'
            state['bound'].add(sock.fileno())
            if state['lose_route_on_bind']:
                state['route'] = 'eth0'
            return
        setsockopt(sock, level, option, value, *a)

    def fake_connect(sock: socket.socket, address: Any) -> None:
        if isinstance(address, tuple) and address[1] == port and address[0] not in ('127.0.0.1', '::1'):
            if sock.fileno() not in state['bound']:
                return connect(
                    sock, ('::ffff:127.0.0.1', port, 0, 0) if sock.family == socket.AF_INET6 else ('127.0.0.1', port)
                )
            assert address[0] == state['address']
            assert state['route'] == 'tailscale0' and state['peer'] == 'synthetic-peer-a'
            assert any('status' in cmd for cmd in state['calls'])
            assert any('route' in cmd for cmd in state['calls'])
            state['connections'].append(address[0])
            return connect(
                sock, ('::ffff:127.0.0.1', port, 0, 0) if sock.family == socket.AF_INET6 else ('127.0.0.1', port)
            )
        if isinstance(address, tuple) and address[0] not in ('127.0.0.1', '::1', '::ffff:127.0.0.1'):
            raise OSError('synthetic fixture rejects external connection')
        return connect(sock, address)

    monkeypatch.setattr(subprocess, 'run', fake_run)
    monkeypatch.setattr(socket, 'getaddrinfo', fake_resolve)
    monkeypatch.setattr(socket.socket, 'setsockopt', fake_setsockopt)
    monkeypatch.setattr(socket.socket, 'connect', fake_connect)
    return state


def settings(tmp_path: Path, db_url: str, fake: FakeSystemOne, name: str = 'model') -> config.Config:
    path = tmp_path / 'config.toml'
    path.write_text(
        f'database_url = "{db_url}"\ndecision_url = "http://{name}:{urlsplit(fake.url).port}"\n'
        'decision_model = "synthetic-model"\napprovals_enabled = true\n'
        'approval_tailscale_peer = "synthetic-peer-a"\n'
    )
    return config.load(path)


def send(cfg: config.Config, auth: dict[str, str], request_id: str) -> None:
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 43210), headers=auth) as client:
        response = client.post('/approve', json={**REQUEST, 'request_id': request_id})
    assert response.status_code == 200 and response.json() == {}


def test_walkthrough(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    send(cfg, auth, 'tailnet-a')
    assert prediction(db)[1] and len(fake.requests) == 1
    assert tailnet['connections'] == ['100.100.100.42']
    print('verified A; one scored case')
    tailnet['peer'] = 'synthetic-peer-b'
    send(cfg, auth, 'tailnet-b')
    assert prediction(db)[2] and len(fake.requests) == 1
    print('peer mismatch; model call count still 1')


@pytest.mark.parametrize(('name', 'address'), [('model', '100.100.100.42'), ('model.test', 'fd7a:115c:a1e0::42')])
def test_verified_names_and_addresses(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    name: str,
    address: str,
) -> None:
    tailnet['address'] = address
    send(settings(tmp_path, cli_env.url, fake, name), auth, 'tailnet-valid')
    assert prediction(db)[1] and tailnet['connections'] == [address]


@pytest.mark.parametrize(('key', 'value'), [('peer', 'synthetic-peer-b'), ('route', 'eth0'), ('name', 'spoof.test.')])
def test_refuses_changed_peer_path_or_name(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    key: str,
    value: str,
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    tailnet[key] = value
    send(cfg, auth, 'tailnet-rejected')
    assert prediction(db)[2] and not fake.requests and not tailnet['connections']


def test_doctor_reports_peer(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    monkeypatch.setattr('brain_dongle.commands.approvals._installed_version', lambda: None)
    monkeypatch.setattr('brain_dongle.approval_hosts.discover_project', lambda _: None)
    monkeypatch.setattr('brain_dongle.approval_setup._receiver', lambda *_: False)
    cli.main(['approvals', 'doctor', '--host', 'demo', '--url', 'http://127.0.0.1:8000', '--reviewer', 'user'])
    assert 'tailscale' in capsys.readouterr().out.lower()


def test_missing_daemon_fails_closed(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    tailnet['daemon'] = False
    send(cfg, auth, 'tailnet-missing')
    assert prediction(db)[2] and not fake.requests and not tailnet['connections']


def test_stale_peer_map_fails_closed(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    tailnet['online'] = False
    send(cfg, auth, 'tailnet-stale')
    assert prediction(db)[2] and not fake.requests and not tailnet['connections']


@pytest.mark.parametrize('peer', ['', '   ', 'invalid peer id'])
def test_invalid_peer_config(tmp_path: Path, peer: str) -> None:
    path = tmp_path / 'config.toml'
    path.write_text(f'approval_tailscale_peer = "{peer}"\n')
    with pytest.raises(ValueError, match='approval_tailscale_peer must'):
        config.load(path)


def test_config_round_trip(cli_env: CliEnv, fake: FakeSystemOne, tmp_path: Path) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    assert vars(cfg)['approval_tailscale_peer'] == 'synthetic-peer-a'


@pytest.mark.parametrize('condition', ['timeout', 'dns_switch', 'lose_route_on_bind'])
def test_changed_route_or_timeout_sends_no_private_data(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    condition: str,
) -> None:
    cfg = settings(tmp_path, cli_env.url, fake)
    tailnet[condition] = True
    send(cfg, auth, 'tailnet-change')
    assert prediction(db)[2] and not fake.requests and not tailnet['connections']
