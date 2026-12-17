"""Live approval transport checks using a synthetic client and model."""

import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import approval_hosts, config, server
from tests.test_cr_live import ALLOW, AUTH, VERSION, Live
from tests.test_cr_observations import TOKEN
from tests.test_fl_tailscale import tailnet as tailnet_fixture
from tests.test_fl_transport import network as network_fixture

pytest_plugins = ['tests.test_cr_live']
network = network_fixture
tailnet = tailnet_fixture
original_subprocess_run = subprocess.run


def configured(live: Live, *, override: str = '', url: str | None = None) -> config.Config:
    path = live.fixture.env.config
    path.write_text(
        'approvals_enabled = true\napproval_click_evidence = true\napprovals_live_enabled = true\n'
        f'decision_url = "{url or live.model.url}"\ndecision_model = "synthetic-model"\n' + override
    )
    return config.load(path)


def deliver(live: Live, cfg: config.Config, *, status: int = 200, **fields: str) -> dict:
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 6500), headers=AUTH) as client:
        response = client.post('/approve', json=live.payload(**fields))
    assert response.status_code == status
    return response.json() if status == 200 else {}


@pytest.mark.parametrize(('value', 'expected'), [('', False), ('false', False), ('true', True)])
def test_config_values(tmp_path: Path, value: str, expected: bool) -> None:
    path = tmp_path / 'config.toml'
    path.write_text(f'allow_insecure_approval_transport = {value}\n' if value else '')
    assert vars(config.load(path))['allow_insecure_approval_transport'] is expected


@pytest.mark.parametrize('value', ['"true"', '1', '[]'])
def test_config_rejects_non_boolean(tmp_path: Path, value: str) -> None:
    path = tmp_path / 'config.toml'
    path.write_text(f'allow_insecure_approval_transport = {value}\n')
    with pytest.raises(ValueError, match=r'allow_insecure_approval_transport.*true or false'):
        config.load(path)


@pytest.mark.parametrize('address', ['192.168.1.2', 'fd00::1', '8.8.8.8'])
def test_explicit_http_opt_in(live: Live, network: list[str], address: str) -> None:
    network[:] = [address]
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    default = configured(live, url=url)
    assert deliver(live, default) == {}
    opted_in = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    assert deliver(live, opted_in) == ALLOW


def test_walkthrough(live: Live, network: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    assert deliver(live, configured(live, url=url)) == {}
    print('Default LAN: manual')
    opted_in = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    assert deliver(live, opted_in) == ALLOW
    print('Explicit opt-in: allow for synthetic proven client')
    monkeypatch.setattr(approval_hosts, 'proven_path', live.original_proof)
    assert deliver(live, opted_in, codex_version=VERSION) == {}
    print('Unsupported client: abstain')


@pytest.mark.parametrize('disabled', ['approvals_enabled', 'approval_click_evidence', 'approvals_live_enabled'])
def test_override_does_not_enable_missing_requirements(live: Live, network: list[str], disabled: str) -> None:
    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    path = live.fixture.env.config
    path.write_text(path.read_text().replace(f'{disabled} = true', f'{disabled} = false'))
    status = 404 if disabled == 'approvals_enabled' else 200
    assert deliver(live, config.load(path), status=status) == {}


def test_revoked_grant_still_abstains(live: Live, network: list[str]) -> None:
    from tests.test_cr_rules import revoke

    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    rule = live.direct()
    cfg = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    assert deliver(live, cfg) == ALLOW
    assert revoke(rule) == 0
    assert deliver(live, cfg) == {}


def test_warnings_and_live_confirmation(
    live: Live, network: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import cli
    from tests.test_cr_rules import DEMO

    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    capsys.readouterr()
    cli.main(['approvals', 'doctor', '--host', DEMO, '--url', 'http://127.0.0.1:8000', '--reviewer', 'user'])
    doctor = capsys.readouterr().out.lower()
    assert 'secrets' in doctor and 'forged' in doctor and 'approval' in doctor
    assert cli.main(['decisions', 'status']) == 0
    status = capsys.readouterr().out.lower()
    assert 'secrets' in status and 'forged' in status and 'approval' in status
    monkeypatch.setattr('builtins.input', lambda prompt: 'no')
    assert live.mode('live') != 0
    confirmation = capsys.readouterr().out.lower()
    assert 'secrets' in confirmation and 'forged' in confirmation and 'approval' in confirmation


def test_receiver_warns_before_sending(live: Live, network: list[str], caplog: pytest.LogCaptureFixture) -> None:
    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    cfg = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    assert deliver(live, cfg) == ALLOW
    warning = caplog.text.lower()
    assert 'secrets' in warning and 'forged' in warning and 'approval' in warning


def test_failed_peer_never_falls_back_to_http(live: Live, network: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    from brain_dongle import approval_transport

    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    cfg = configured(
        live,
        url=url,
        override='allow_insecure_approval_transport = true\napproval_tailscale_peer = "synthetic-peer-a"\n',
    )

    def reject(*args: object, **kwargs: object) -> None:
        raise approval_transport.TransportBlocked('synthetic peer mismatch')

    monkeypatch.setattr(approval_transport, 'verify_peer', reject)
    live.model.requests.clear()
    assert deliver(live, cfg) == {}
    assert not live.model.requests


def test_changed_route_during_score_never_grants(live: Live, network: list[str]) -> None:
    from typing import Any

    from tests.fakesystemone import answers_for

    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    cfg = configured(live, url=url, override='allow_insecure_approval_transport = true\n')

    def change_route(body: dict[str, Any]) -> dict[str, Any]:
        network[:] = ['192.168.1.3']
        return answers_for(body)

    live.model.reply = change_route
    live.model.requests.clear()
    assert deliver(live, cfg) == {}
    assert live.model.requests


def test_override_preserves_deadline(live: Live, network: list[str], db: psycopg.Connection) -> None:
    from tests.test_cr_live import install_policy

    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    live.direct()
    cfg = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    install_policy(db, deadline=0.01)
    live.model.stall = True
    assert deliver(live, cfg) == {}


def test_unproven_clicks_do_not_grant(live: Live, network: list[str]) -> None:
    for _ in range(3):
        live.vote('make check', proven=False)
    network[:] = ['192.168.1.2']
    url = f'http://model.test:{urlsplit(live.model.url).port}'
    cfg = configured(live, url=url, override='allow_insecure_approval_transport = true\n')
    assert deliver(live, cfg) == {}


def test_verified_tls_allows_live(live: Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import socket
    import ssl
    from datetime import UTC, datetime, timedelta

    import httpcore2
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    from tests.fakesystemone import FakeSystemOne

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path, key_path = tmp_path / 'cert.pem', tmp_path / 'key.pem'
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    fake = FakeSystemOne()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_path, key_path)
    fake.server.socket = context.wrap_socket(fake.server.socket, server_side=True)
    fake.start()
    original_resolve = socket.getaddrinfo

    def resolve(host: Any, port: Any, *args: Any, **kwargs: Any) -> list:
        if host in ('localhost', b'localhost'):
            host = '127.0.0.1'
        return original_resolve(host, port, *args, **kwargs)

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    trusted = ssl.create_default_context(cafile=str(cert_path))
    monkeypatch.setattr(httpcore2, 'default_ssl_context', lambda **kwargs: trusted)
    try:
        live.direct()
        cfg = configured(live, url=f'https://localhost:{urlsplit(fake.url).port}')
        result = deliver(live, cfg)
        assert fake.requests
        assert result == ALLOW
    finally:
        fake.stop()


def test_verified_peer_allows_live(live: Live, tailnet: dict, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_run = subprocess.run

    def run(args: Any, *a: Any, **kw: Any) -> Any:
        if str(args[0]) in ('tailscale', 'ip'):
            return fake_run(args, *a, **kw)
        return original_subprocess_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, 'run', run)
    live.direct()
    url = f'http://model:{urlsplit(live.model.url).port}'
    cfg = configured(live, url=url, override='approval_tailscale_peer = "synthetic-peer-a"\n')
    live.model.requests.clear()
    result = deliver(live, cfg)
    assert tailnet['connections'] and live.model.requests
    assert result == ALLOW


def test_missing_project_trust_abstains(live: Live, db: psycopg.Connection) -> None:
    live.direct()
    assert deliver(live, live.cfg) == ALLOW
    db.execute('delete from approval_projects')
    assert deliver(live, live.cfg) == {}
