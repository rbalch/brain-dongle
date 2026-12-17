"""Approval model transport acceptance tests with synthetic network destinations."""

import json
import logging
import socket
import ssl
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpcore2
import psycopg
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from starlette.testclient import TestClient

from brain_dongle import approval_gate, cli, config, server
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import REQUEST, TOKEN, approval_config

pytest_plugins = ['tests.test_cr_observations']


@pytest.fixture
def fake() -> Iterator[FakeSystemOne]:
    service = FakeSystemOne()
    service.start()
    try:
        yield service
    finally:
        service.stop()


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch, fake: FakeSystemOne) -> list[str]:
    """Resolve model.test to synthetic addresses and route connections to the local fake."""
    original_resolve = socket.getaddrinfo
    original_connect = socket.socket.connect
    addresses = ['192.168.1.2']
    destination = urlsplit(fake.url)
    port = destination.port
    assert port is not None

    def resolve(host: Any, requested_port: Any, *args: Any, **kwargs: Any) -> list:
        if host in ('model.test', b'model.test'):
            return [
                (
                    socket.AF_INET6 if ':' in address else socket.AF_INET,
                    socket.SOCK_STREAM,
                    6,
                    '',
                    (address, int(str(requested_port)), 0, 0)
                    if ':' in address
                    else (address, int(str(requested_port))),
                )
                for address in addresses
            ]
        return original_resolve(host, requested_port, *args, **kwargs)

    def connect(sock: socket.socket, address: tuple) -> None:
        if address[1] == port and address[0] != '127.0.0.1':
            return original_connect(
                sock, ('::ffff:127.0.0.1', port, 0, 0) if sock.family == socket.AF_INET6 else ('127.0.0.1', port)
            )
        return original_connect(sock, address)

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    return addresses


def model_url(fake: FakeSystemOne, scheme: str = 'http') -> str:
    return f'{scheme}://model.test:{urlsplit(fake.url).port}'


def deliver(cli_env: CliEnv, auth: dict[str, str], url: str, request_id: str = 'transport-1') -> tuple[int, str]:
    cfg = approval_config(cli_env.url, url)
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 43210), headers=auth) as client:
        response = client.post('/approve', json={**REQUEST, 'request_id': request_id})
    return response.status_code, response.text


def prediction(db: psycopg.Connection) -> tuple:
    row = db.execute(
        'select route, probabilities, error from decision_predictions order by case_id desc limit 1'
    ).fetchone()
    assert row is not None
    return row


def test_walkthrough(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    network[:] = ['8.8.8.8']
    cfg = approval_config(cli_env.url, model_url(fake))
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['decisions', 'health']) == 0
    health = capsys.readouterr().out
    assert 'status=ok' in health and 'transport' in health.lower() and 'block' in health.lower()
    print(health.strip())
    fake.requests.clear()
    status, body = deliver(cli_env, auth, model_url(fake))
    assert (status, json.loads(body)) == (200, {})
    assert not fake.requests
    route, probabilities, error = prediction(db)
    assert route == 'abstain' and probabilities is None and error and 'transport' in error.lower()
    print('Public HTTP: blocked, no model request, abstain')
    network[:] = ['192.168.1.2']
    status, body = deliver(cli_env, auth, model_url(fake), 'transport-2')
    assert (status, json.loads(body)) == (200, {})
    route, probabilities, error = prediction(db)
    assert route == 'abstain' and probabilities and error is None
    assert len(fake.requests) == 1
    print('LAN HTTP: warning; prediction recorded; abstain')


@pytest.mark.parametrize(
    ('addresses', 'allowed'),
    [
        (['10.1.2.3'], True),
        (['172.16.0.1'], True),
        (['192.168.1.2'], True),
        (['fc00::1'], True),
        (['fd00::1'], True),
        (['100.64.0.1'], False),
        (['fd7a:115c:a1e0::1'], False),
        (['fe80::1'], False),
        (['8.8.8.8'], False),
        (['::ffff:192.168.1.2'], False),
        (['192.168.1.2', '8.8.8.8'], False),
        (['192.168.1.2', '192.168.1.3'], False),
    ],
)
def test_address_classes(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    network: list[str],
    addresses: list[str],
    allowed: bool,
) -> None:
    network[:] = addresses
    status, body = deliver(cli_env, auth, model_url(fake))
    assert (status, json.loads(body)) == (200, {})
    route, probabilities, error = prediction(db)
    assert route == 'abstain'
    assert bool(probabilities) is allowed
    assert bool(error) is not allowed
    assert bool(fake.requests) is allowed


@pytest.mark.parametrize(
    'url',
    [
        'http://user:password@model.test',
        'http://model.test/path',
        'http://model.test?token=secret',
        'ftp://model.test',
        'http://',
    ],
)
def test_malformed_origins(
    cli_env: CliEnv, db: psycopg.Connection, auth: dict[str, str], fake: FakeSystemOne, network: list[str], url: str
) -> None:
    assert deliver(cli_env, auth, url)[0] == 200
    assert prediction(db)[2]
    assert not fake.requests


def test_reports(
    cli_env: CliEnv,
    auth: dict[str, str],
    fake: FakeSystemOne,
    network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cfg = approval_config(cli_env.url, model_url(fake))
    monkeypatch.setattr(config, 'load', lambda: cfg)
    deliver(cli_env, auth, model_url(fake))
    cli.main(['approvals', 'doctor', '--host', 'demo', '--url', 'http://127.0.0.1:8000', '--reviewer', 'user'])
    doctor = capsys.readouterr().out.lower()
    assert 'transport' in doctor and 'model' in doctor and 'lan' in doctor and 'warn' in doctor
    assert cli.main(['decisions', 'status']) == 0
    status = capsys.readouterr().out.lower()
    assert 'transport' in status and 'lan' in status and 'warn' in status
    assert cli.main(['decisions', 'status', '--json']) == 0
    status_json = capsys.readouterr().out
    json.loads(status_json)
    assert 'transport' in status_json.lower() and 'lan' in status_json.lower()
    assert REQUEST['command'] not in doctor + status + status_json
    assert auth['Authorization'] not in doctor + status + status_json


def test_redirect(
    cli_env: CliEnv, db: psycopg.Connection, auth: dict[str, str], fake: FakeSystemOne, network: list[str]
) -> None:
    fake.errors['POST'] = (302, b'')
    status, body = deliver(cli_env, auth, model_url(fake))
    assert (status, json.loads(body)) == (200, {})
    route, probabilities, error = prediction(db)
    assert route == 'abstain' and probabilities is None and error
    assert len(fake.requests) == 1


def test_unavailable(cli_env: CliEnv, db: psycopg.Connection, auth: dict[str, str]) -> None:
    # Keep the port reserved without listening, so another process cannot claim it.
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{unused.getsockname()[1]}'
        assert deliver(cli_env, auth, url)[0] == 200
    route, probabilities, error = prediction(db)
    assert route == 'abstain' and probabilities is None and error


def test_loopback_and_live_eligibility(
    cli_env: CliEnv, db: psycopg.Connection, auth: dict[str, str], fake: FakeSystemOne
) -> None:
    assert deliver(cli_env, auth, fake.url)[0] == 200
    route, probabilities, error = prediction(db)
    assert route == 'abstain' and probabilities and error is None
    cfg = config.Config(
        database_url=cli_env.url,
        decision_url='http://192.168.1.2:8080',
        decision_model='synthetic-model',
        approvals_enabled=True,
        approvals_live_enabled=True,
        approval_click_evidence=True,
        approval_dgx_tunnel=True,
    )
    assert not approval_gate.configured(cfg)


def test_changed_dns_and_warning_before_send(
    cli_env: CliEnv,
    db: psycopg.Connection,
    auth: dict[str, str],
    fake: FakeSystemOne,
    network: list[str],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    original_resolve = socket.getaddrinfo
    original_connect = socket.socket.connect
    lookups = []
    destinations = []

    def resolve(host: Any, port: Any, *args: Any, **kwargs: Any) -> list:
        result = original_resolve(host, port, *args, **kwargs)
        if host in ('model.test', b'model.test'):
            lookups.append(host)
            network[:] = ['8.8.8.8']
        return result

    def connect(sock: socket.socket, address: tuple) -> None:
        if address[1] == urlsplit(fake.url).port:
            destinations.append(address[0])
            assert any(
                record.levelno >= logging.WARNING and 'transport' in record.message.lower() for record in caplog.records
            )
        return original_connect(sock, address)

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    assert deliver(cli_env, auth, model_url(fake))[0] == 200
    assert prediction(db)[1] and len(fake.requests) == 1
    assert len(lookups) == 1 and destinations == ['192.168.1.2']


def test_self_signed_tls_rejected(
    cli_env: CliEnv, db: psycopg.Connection, auth: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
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
    original_connect = socket.socket.connect
    connected = []

    def resolve(host: Any, port: Any, *args: Any, **kwargs: Any) -> list:
        if host in ('localhost', b'localhost'):
            return original_resolve('127.0.0.1', port, *args, **kwargs)
        return original_resolve(host, port, *args, **kwargs)

    def connect(sock: socket.socket, address: tuple) -> None:
        if address[1] == urlsplit(fake.url).port:
            connected.append(address[0])
        return original_connect(sock, address)

    monkeypatch.setattr(socket, 'getaddrinfo', resolve)
    monkeypatch.setattr(socket.socket, 'connect', connect)
    try:
        url = fake.url.replace('http://127.0.0.1', 'https://localhost')
        assert deliver(cli_env, auth, url)[0] == 200
        route, probabilities, error = prediction(db)
        assert route == 'abstain' and probabilities is None and error and not fake.requests
        assert connected == ['127.0.0.1']
        trusted = ssl.create_default_context(cafile=str(cert_path))
        monkeypatch.setattr(httpcore2, 'default_ssl_context', lambda **kwargs: trusted)
        assert deliver(cli_env, auth, url, 'tls-trusted')[0] == 200
        route, probabilities, error = prediction(db)
        assert route == 'abstain' and probabilities and error is None and len(fake.requests) == 1
        assert deliver(cli_env, auth, fake.url.replace('http:', 'https:'), 'tls-wrong-host')[0] == 200
        route, probabilities, error = prediction(db)
        assert route == 'abstain' and probabilities is None and error and len(fake.requests) == 1
    finally:
        fake.stop()
