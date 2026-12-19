"""CLI acceptance checks for the read-only local setup preview."""

import json
import os
import socket
import subprocess
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

import psycopg
import pytest

from brain_dongle import cli
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import counts

pytest_plugins = ('tests.test_cr_observations',)


class Receiver:
    def __init__(self) -> None:
        self.status = 404
        receiver = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                assert self.path == '/approve'
                assert not self.headers.get('Authorization')
                self.rfile.read(int(self.headers.get('Content-Length', '0')))
                self.send_response(receiver.status)
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        self.thread = Thread(target=self.server.serve_forever, kwargs={'poll_interval': 0.01})


@pytest.fixture
def receiver() -> Iterator[Receiver]:
    service = Receiver()
    service.thread.start()
    try:
        yield service
    finally:
        service.server.shutdown()
        service.server.server_close()
        service.thread.join(timeout=5)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / 'home'
    home.mkdir()
    monkeypatch.setenv('HOME', str(home))
    monkeypatch.delenv('CODEX_HOME', raising=False)
    scripts = tmp_path / 'bin'
    scripts.mkdir()
    codex_cli = scripts / 'codex'
    codex_cli.write_text('#!/bin/sh\nprintf "codex-cli 0.178.0\\n"\n')
    codex_cli.chmod(0o700)
    monkeypatch.setenv('PATH', f'{scripts}:{os.environ["PATH"]}')
    codex = home / '.codex'
    codex.mkdir()
    (codex / 'config.toml').write_text('approvals_reviewer = "user"\n')
    root = tmp_path / 'Project'
    root.mkdir()
    subprocess.run(['git', 'init', '-q', str(root)], check=True, timeout=5)
    subprocess.run(
        ['git', '-C', str(root), 'remote', 'add', 'origin', 'https://example.test/org/demo.git'], check=True, timeout=5
    )
    local = root / '.codex'
    local.mkdir()
    (local / 'config.toml').write_text('approvals_reviewer = "auto_review"\n')
    nested = root / 'nested'
    nested.mkdir()
    monkeypatch.chdir(nested)
    return root


def snapshot(root: Path, home: Path, db: psycopg.Connection) -> tuple[dict[str, bytes], tuple[int, int]]:
    files = {str(p): p.read_bytes() for base in (root, home) for p in base.rglob('*') if p.is_file()}
    return files, counts(db)


def preview(receiver: Receiver, credential: Path) -> int:
    return cli.main(
        [
            'approvals',
            'setup',
            '--preview',
            '--host',
            'demo',
            '--client',
            'codex',
            '--credential-file',
            str(credential),
            '--url',
            receiver.url,
        ]
    )


def test_walkthrough(
    project: Path,
    credential: Path,
    cli_env: CliEnv,
    db: psycopg.Connection,
    receiver: Receiver,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = snapshot(project, Path.home(), db)
    preview(receiver, credential)
    first = capsys.readouterr().out
    print(first)
    assert 'decision_url' in first and 'decision_model' in first
    assert '404' in first and 'auto_review' in first
    assert 'blocked' in first.lower()
    assert snapshot(project, Path.home(), db) == before
    assert not cli_env.config.exists()

    cli_env.config.write_text(
        f'approvals_enabled = true\ndecision_url = "{fake.url}"\ndecision_model = "synthetic-model"\n'
    )
    receiver.status = 401
    before = snapshot(project, Path.home(), db)
    config_before = cli_env.config.read_bytes()
    preview(receiver, credential)
    second = capsys.readouterr().out
    print(second)
    assert '401' in second and 'reachable' in second.lower()
    assert 'model' in second.lower() and 'healthy' in second.lower()
    assert 'proposed' in second.lower() and 'hook' in second.lower()
    assert snapshot(project, Path.home(), db) == before
    assert cli_env.config.read_bytes() == config_before


@pytest.mark.parametrize('status, expected', [(401, '401'), (404, '404'), (503, '503')])
def test_doctor_receiver_status(
    project: Path, credential: Path, receiver: Receiver, status: int, expected: str, capsys: pytest.CaptureFixture[str]
) -> None:
    receiver.status = status
    cli.main(['approvals', 'doctor', '--host', 'demo', '--url', receiver.url])
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize('command', ['setup', 'doctor'])
def test_local_checks_report_all_blockers_without_writes(
    command: str,
    project: Path,
    credential: Path,
    db: psycopg.Connection,
    receiver: Receiver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    before = snapshot(project, Path.home(), db)
    args = ['approvals', command, '--host', 'demo', '--url', receiver.url]
    if command == 'setup':
        args += ['--preview', '--client', 'codex', '--credential-file', str(credential)]
    cli.main(args)
    output = capsys.readouterr().out
    assert all(value in output.lower() for value in ('decision_url', 'decision_model', '404', 'auto_review'))
    assert str(project) in output
    assert snapshot(project, Path.home(), db) == before


def test_preview_infers_local_defaults(
    project: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr('socket.gethostname', lambda: 'demo')
    cli.main(['approvals', 'setup', '--preview', '--url', receiver.url])
    output = capsys.readouterr().out
    assert 'demo' in output.lower() and 'codex' in output.lower()
    assert str(project) in output


@pytest.mark.parametrize('command', ['setup', 'doctor'])
def test_stale_receiver_is_possible_not_certain(
    command: str,
    project: Path,
    credential: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cli_env.config.write_text('approvals_enabled = true\n')
    args = ['approvals', command, '--host', 'demo', '--url', receiver.url]
    if command == 'setup':
        args += ['--preview', '--client', 'codex', '--credential-file', str(credential)]
    cli.main(args)
    output = capsys.readouterr().out.lower()
    assert '404' in output and 'stale' in output
    assert 'possible' in output or 'may' in output


def test_preview_reports_unsafe_credential(
    project: Path, credential: Path, receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    credential.chmod(0o644)
    preview(receiver, credential)
    output = capsys.readouterr().out.lower()
    assert 'credential' in output and ('unsafe' in output or 'permission' in output)


def test_preview_reports_wrong_host(
    project: Path, credential: Path, receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    cli.main(
        [
            'approvals',
            'setup',
            '--preview',
            '--host',
            'other',
            '--client',
            'codex',
            '--credential-file',
            str(credential),
            '--url',
            receiver.url,
        ]
    )
    output = capsys.readouterr().out.lower()
    assert 'host' in output and ('missing' in output or 'not enrolled' in output)


def test_preview_reports_missing_database(
    project: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv('BDONGLE_DATABASE_URL', 'postgresql:///missing_test?host=/nonexistent/sr09-socket')
    cli.main(['approvals', 'setup', '--preview', '--host', 'demo', '--client', 'codex', '--url', receiver.url])
    output = capsys.readouterr().out.lower()
    assert 'database' in output and '404' in output


def test_preview_reports_offline_receiver(
    project: Path, credential: Path, receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    receiver.server.shutdown()
    receiver.server.server_close()
    preview(receiver, credential)
    output = capsys.readouterr().out.lower()
    assert 'connection' in output or 'offline' in output


def test_preview_reports_unhealthy_model_and_disabled_approvals(
    project: Path,
    credential: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake.errors['GET'] = (503, b'')
    cli_env.config.write_text(f'decision_url = "{fake.url}"\ndecision_model = "synthetic-model"\n')
    preview(receiver, credential)
    output = capsys.readouterr().out.lower()
    assert 'model' in output and ('unhealthy' in output or 'unavailable' in output)
    assert 'approvals' in output and 'disabled' in output


@pytest.mark.parametrize(
    'url, expected',
    [
        ('http://192.168.1.2:8080', 'lan'),
        ('http://203.0.113.1:8080', 'blocked'),
    ],
)
def test_preview_reports_transport_policy(
    project: Path,
    credential: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    url: str,
    expected: str,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_connect = socket.socket.connect

    def local_only(sock: socket.socket, address: tuple[str, int]) -> None:
        if isinstance(address, tuple) and address[0] != '127.0.0.1':
            raise OSError('synthetic network blocked')
        original_connect(sock, address)

    monkeypatch.setattr(socket.socket, 'connect', local_only)
    cli_env.config.write_text(f'decision_url = "{url}"\ndecision_model = "synthetic-model"\n')
    preview(receiver, credential)
    output = capsys.readouterr().out.lower()
    assert expected in output


def test_codex_home_and_each_hook_are_checked(
    project: Path,
    credential: Path,
    receiver: Receiver,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex_home = tmp_path / 'alternate-codex'
    codex_home.mkdir()
    (codex_home / 'config.toml').write_text('approvals_reviewer = "auto_review"\n')
    cli.main(
        [
            'approvals',
            'setup',
            '--host',
            'demo',
            '--client',
            'codex',
            '--credential-file',
            str(credential),
            '--url',
            receiver.url,
        ]
    )
    setup = capsys.readouterr().out
    proposed, _ = json.JSONDecoder().raw_decode(setup[setup.index('{') :])
    del proposed['hooks']['PermissionRequest']
    (codex_home / 'hooks.json').write_text(json.dumps(proposed))
    monkeypatch.setenv('CODEX_HOME', str(codex_home))
    preview(receiver, credential)
    output = capsys.readouterr().out
    assert 'auto_review' in output
    assert 'PreToolUse hook: installed' in output
    assert 'PermissionRequest hook: missing' in output
    (codex_home / 'hooks.json').write_text(
        '{"hooks":{"PreToolUse":[{"matcher":"Bash","hooks":[{"type":"command",'
        '"timeout":3,"command":"echo bdongle"}]}]}}'
    )
    preview(receiver, credential)
    assert 'PreToolUse hook: missing' in capsys.readouterr().out


def test_invalid_config_still_checks_receiver_and_database(
    project: Path, credential: Path, cli_env: CliEnv, receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text('decision_url = "http://127.0.0.1:1234"\n')
    preview(receiver, credential)
    output = capsys.readouterr().out.lower()
    assert 'invalid' in output and '404' in output and 'enrolled' in output
