"""Acceptance checks for host enrollment and approval isolation."""

import json
import os
import subprocess
import sys
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import UUID, uuid4

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, server
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import REQUEST, TOKEN, approval_config, counts
from tests.test_server import INIT, MCP_HEADERS

pytest_plugins = ('tests.test_cr_observations',)

HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'codex-approval.sh'
REMOTE = 'https://example.test/synthetic/project.git'
VERSION = 'codex-cli 0.178.0'
AUTH = {'Authorization': f'Bearer {TOKEN}'}
COMMAND = 'printf "first\\nsecond"'
DESCRIPTION = 'Synthetic description\nwith tabs\there'


@pytest.mark.parametrize('command', ['enroll', 'setup', 'doctor', 'trust', 'mode', 'remove'])
def test_approvals_commands_have_help(command: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(['approvals', command, '--help'])
    assert result.value.code == 0
    assert command in capsys.readouterr().out


def op(command: str, *options: str) -> int:
    return cli.main(['approvals', command, '--host', 'demo', *options])


def git(path: Path, *args: str) -> str:
    return subprocess.check_output(['git', '-C', str(path), *args], text=True, timeout=5).strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    project = tmp_path / 'original'
    project.mkdir()
    git(project, 'init', '-q')
    git(project, '-c', 'user.name=Demo', '-c', 'user.email=demo@example.test', 'commit', '-qm', 'seed', '--allow-empty')
    git(project, 'remote', 'add', 'origin', REMOTE)
    return project


@pytest.fixture
def worktree(repo: Path, tmp_path: Path) -> Path:
    root = tmp_path / 'linked'
    git(repo, 'worktree', 'add', '-qb', 'linked', str(root))
    return root


class Relay:
    """Forward the local hook's real HTTP traffic to the ASGI app in the test schema."""

    def __init__(self, client: TestClient) -> None:
        self.calls: list[tuple[dict, int]] = []
        self.retry = False

        class Handler(BaseHTTPRequestHandler):
            def do_POST(handler) -> None:
                body = handler.rfile.read(int(handler.headers['Content-Length']))
                response = client.post(self.path_for(handler), content=body, headers=dict(handler.headers))
                self.calls.append((json.loads(body), response.status_code))
                status = 503 if self.retry else response.status_code
                self.retry = False
                handler.send_response(status)
                handler.end_headers()
                # Even a response purporting to allow must never reach Codex.
                handler.wfile.write(b'{"hookSpecificOutput":{"decision":{"behavior":"allow"}}}')

            def log_message(self, format: str, *_args: object) -> None:
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    @staticmethod
    def path_for(handler: BaseHTTPRequestHandler) -> str:
        assert handler.path == '/approve'
        return handler.path


@pytest.fixture
def relay(client: TestClient) -> Iterator[Relay]:
    proxy = Relay(client)
    worker = Thread(target=proxy.server.serve_forever, kwargs={'poll_interval': 0.01})
    worker.start()
    try:
        yield proxy
    finally:
        proxy.server.shutdown()
        proxy.server.server_close()
        worker.join(timeout=5)


@pytest.fixture
def hook_env(credential: Path, relay: Relay, tmp_path: Path) -> dict[str, str]:
    scripts = tmp_path / 'bin'
    scripts.mkdir()
    codex = scripts / 'codex'
    codex.write_text(f'#!/usr/bin/env bash\nprintf "%s\\n" "{VERSION}"\n')
    codex.chmod(0o700)
    return {
        **os.environ,
        'BDONGLE_APPROVAL_HOST': 'demo',
        'BDONGLE_APPROVAL_URL': relay.url,
        'BDONGLE_APPROVAL_TOKEN_FILE': str(credential),
        'PATH': f'{scripts}:{Path(sys.executable).parent}:{os.environ["PATH"]}',
    }


def notice(cwd: Path) -> dict:
    return {
        'hook_event_name': 'PermissionRequest',
        'tool_name': 'Bash',
        'session_id': str(uuid4()),
        'turn_id': str(uuid4()),
        'cwd': str(cwd),
        'tool_input': {'command': COMMAND, 'description': DESCRIPTION},
        'transcript_path': '/synthetic/private/never-forward.jsonl',
    }


def run_hook(env: dict[str, str], event: dict, cwd: Path) -> None:
    result = subprocess.run(
        ['bash', str(HOOK)],
        check=False,
        env=env,
        cwd=cwd,
        input=json.dumps(event),
        capture_output=True,
        text=True,
        timeout=6,
    )
    assert (result.returncode, result.stdout, result.stderr) == (0, '', '')


def trust(repo: Path, hook_env: dict[str, str]) -> None:
    run_hook(hook_env, notice(repo), repo)
    assert op('trust', '--project', str(repo)) == 0
    assert op('mode', 'observe', '--project', str(repo)) == 0


def test_enrollment_setup_and_cleanup(
    client: TestClient,
    credential: Path,
    capsys: pytest.CaptureFixture[str],
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    token = credential.read_text().strip()
    assert token and token != TOKEN and credential.stat().st_mode & 0o777 == 0o600
    assert credential.parent.stat().st_mode & 0o777 == 0o700
    monkeypatch.chdir(repo)
    before = git(repo, 'status', '--porcelain')
    assert op('setup', '--client', 'codex', '--credential-file', str(credential)) == 0
    shown = capsys.readouterr().out
    assert 'demo' in shown and 'approvals_reviewer' in shown and '/hooks' in shown
    assert 'PreToolUse' in shown and 'PermissionRequest' in shown
    assert token not in shown and TOKEN not in shown
    assert git(repo, 'status', '--porcelain') == before
    assert op('remove') == 0
    assert 'remove' in capsys.readouterr().out.lower()
    assert client.post('/approve', json=REQUEST).status_code == 401


def test_declined_mutation_creates_no_credential(cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr('builtins.input', lambda _: 'no')
    credential = cli_env.root / 'private' / 'demo.token'
    assert op('enroll', '--credential-file', str(credential)) != 0
    assert not credential.exists()


def test_credential_route_isolation(client: TestClient) -> None:
    assert client.post('/approve', json=REQUEST).status_code == 200
    assert client.post('/approve', json=REQUEST, headers=AUTH).status_code == 401
    assert client.post('/prime?tool=codex', json={'cwd': '/x'}).status_code == 401
    assert client.post('/mcp', json=INIT).status_code == 401
    assert client.post('/prime?tool=codex', json={'cwd': '/x'}, headers=AUTH).status_code == 200
    assert client.post('/mcp', json=INIT, headers={**MCP_HEADERS, **AUTH}).status_code == 200


@pytest.mark.parametrize('mismatch', ['remote', 'clone', 'ambiguous'])
def test_project_identity_mismatch(
    repo: Path, worktree: Path, relay: Relay, hook_env: dict[str, str], db: psycopg.Connection, mismatch: str
) -> None:
    trust(repo, hook_env)
    cwd = worktree
    if mismatch == 'remote':
        git(repo, 'remote', 'set-url', 'origin', 'https://example.test/synthetic/other.git')
    elif mismatch == 'ambiguous':
        git(repo, 'config', '--add', 'remote.origin.url', 'https://example.test/synthetic/other.git')
    else:
        cwd = repo.parent / 'clone'
        git(repo.parent, 'clone', '-q', str(repo), str(cwd))
        git(cwd, 'remote', 'set-url', 'origin', REMOTE)
    run_hook(hook_env, notice(cwd), repo)
    assert relay.calls[-1][1] == 200
    row = db.execute('select snapshot from decision_events order by id desc limit 1').fetchone()
    assert row is not None and row[0]['project_trusted'] is False


def test_another_host_cannot_claim_demo(client: TestClient) -> None:
    assert client.post('/approve', json={**REQUEST, 'host': 'other'}).status_code == 403


@pytest.mark.parametrize('failure', ['offline', 'missing-field', 'credential', 'insecure-url', 'pre-tool-use'])
def test_hook_abstains_on_failure(
    failure: str, repo: Path, hook_env: dict[str, str], relay: Relay, db: psycopg.Connection, tmp_path: Path
) -> None:
    event = notice(repo)
    if failure == 'offline':
        hook_env['BDONGLE_APPROVAL_URL'] = 'http://127.0.0.1:1'
    elif failure == 'insecure-url':
        hook_env['BDONGLE_APPROVAL_URL'] = relay.url.replace('127.0.0.1', 'insecure.example.test')
    elif failure == 'missing-field':
        del event['turn_id']
    elif failure == 'credential':
        bad = tmp_path / 'wrong.token'
        bad.write_text('a' * 43)
        bad.chmod(0o600)
        hook_env['BDONGLE_APPROVAL_TOKEN_FILE'] = str(bad)
    else:
        event.update(hook_event_name='PreToolUse', tool_use_id=str(uuid4()))
    run_hook(hook_env, event, repo)
    assert [status for _, status in relay.calls] == ([401] if failure == 'credential' else [])
    assert counts(db) == (0, 0)


def test_retry_keeps_request_id(repo: Path, hook_env: dict[str, str], relay: Relay, db: psycopg.Connection) -> None:
    relay.retry = True
    run_hook(hook_env, notice(repo), repo)
    assert len(relay.calls) == 2
    assert relay.calls[0][0] == relay.calls[1][0]
    assert counts(db) == (1, 1)


def test_enrolled_hosts_have_separate_request_namespaces(
    client: TestClient, credential: Path, db: psycopg.Connection
) -> None:
    other_file = credential.with_name('other.token')
    assert cli.main(['approvals', 'enroll', '--host', 'other', '--credential-file', str(other_file)]) == 0
    other_token = other_file.read_text().strip()
    assert other_token != credential.read_text().strip()
    assert client.post('/approve', json=REQUEST).status_code == 200
    assert client.post('/approve', json=REQUEST, headers={'Authorization': f'Bearer {other_token}'}).status_code == 200
    assert db.execute('select host from decision_events order by host').fetchall() == [('demo',), ('other',)]


def test_default_approval_route_stays_off_with_a_model(
    cli_env: CliEnv, auth: dict[str, str], fake: FakeSystemOne, db: psycopg.Connection
) -> None:
    from brain_dongle.config import Config

    cfg = Config(database_url=cli_env.url, decision_url=fake.url, decision_model='synthetic-model')
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 3210)) as client:
        assert client.post('/approve', json=REQUEST, headers=auth).status_code == 404
    assert counts(db) == (0, 0)


def test_remote_plain_http_cannot_submit(
    cli_env: CliEnv, auth: dict[str, str], fake: FakeSystemOne, db: psycopg.Connection
) -> None:
    cfg = approval_config(cli_env.url, fake.url)
    with TestClient(server.build_app(cfg, TOKEN), client=('192.0.2.1', 3210)) as client:
        response = client.post('/approve', json=REQUEST, headers={**auth, 'X-Forwarded-Proto': 'https'})
    assert response.status_code == 403
    assert counts(db) == (0, 0)


@pytest.mark.parametrize('failure', ['version', 'reviewer', 'transport', 'revoked'])
def test_doctor_blocks_readiness(
    failure: str, repo: Path, hook_env: dict[str, str], relay: Relay, capsys: pytest.CaptureFixture[str]
) -> None:
    if failure == 'version':
        codex = Path(hook_env['PATH'].split(':')[0]) / 'codex'
        codex.write_text('#!/usr/bin/env bash\nexit 1\n')
    trust(repo, hook_env)
    if failure == 'revoked':
        assert op('remove') == 0
    capsys.readouterr()
    reviewer = 'auto_review' if failure == 'reviewer' else 'user'
    url = 'http://insecure.example.test' if failure == 'transport' else relay.url
    assert op('doctor', '--url', url, '--reviewer', reviewer) != 0
    captured = capsys.readouterr()
    report = captured.out + captured.err
    assert failure in report.lower()
    assert 'live mode unavailable' in report.lower()


def test_walkthrough(
    repo: Path,
    worktree: Path,
    hook_env: dict[str, str],
    relay: Relay,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trust(repo, hook_env)
    event = notice(worktree)
    run_hook(hook_env, event, repo)
    first, second = relay.calls
    assert first[1] == second[1] == 200
    assert first[0]['request_id'] != second[0]['request_id']
    assert UUID(second[0]['request_id'])
    assert 'transcript_path' not in second[0]
    row = db.execute('select id from decision_cases order by id desc limit 1').fetchone()
    assert row is not None
    capsys.readouterr()
    assert cli.main(['decisions', 'show', str(row[0]), '--json']) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['host'] == 'demo' and shown['route'] == 'abstain'
    evidence = shown['evidence']
    assert evidence['project_trusted'] is True and evidence['cwd'] == str(worktree)
    assert evidence['session_id'] == event['session_id'] and evidence['turn_id'] == event['turn_id']
    assert evidence['command'] == COMMAND and evidence['description'] == DESCRIPTION
    monkeypatch.chdir(worktree)
    assert op('doctor', '--url', relay.url, '--reviewer', 'user') != 0
    report = capsys.readouterr().out
    assert VERSION in report and 'live mode unavailable' in report.lower()
    print(f'Enrolled {shown["host"]}; matching linked worktree; observed request {row[0]}; live mode unavailable')


def test_doctor_does_not_use_another_project_evidence(
    repo: Path,
    tmp_path: Path,
    hook_env: dict[str, str],
    relay: Relay,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    trust(repo, hook_env)
    other = tmp_path / 'other'
    other.mkdir()
    git(other, 'init', '-q')
    git(other, 'remote', 'add', 'origin', 'https://example.test/other/project.git')
    monkeypatch.chdir(other)
    capsys.readouterr()
    assert op('doctor', '--url', relay.url, '--reviewer', 'user') != 0
    output = capsys.readouterr().out
    assert 'Observation readiness: unavailable' in output
    assert op('doctor', '--url', relay.url) != 0
    capsys.readouterr()
    assert op('doctor', '--url', relay.url, '--reviewer', 'user', '--project', str(repo)) == 0
    output = capsys.readouterr().out
    assert 'Remote observation evidence: available' in output
    assert 'Observation readiness: unavailable' in output
