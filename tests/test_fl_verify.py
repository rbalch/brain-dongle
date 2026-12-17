"""Synthetic first scored approval walkthrough through the local setup CLI."""

import json
import os
import re
import subprocess
import time
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any, Protocol

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, server
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import TOKEN, approval_config

pytest_plugins = ('tests.test_fl_install',)


class ReceiverView(Protocol):
    url: str
    deliveries: list[tuple[bytes, dict[str, str]]]


@pytest.fixture
def receiver(cli_env: CliEnv, fake: FakeSystemOne) -> Iterator[ReceiverView]:
    cfg = approval_config(cli_env.url, fake.url)
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 43210)) as client:
        deliveries: list[tuple[bytes, dict[str, str]]] = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers['Content-Length']))
                if body:
                    deliveries.append((body, dict(self.headers)))
                response = client.post(self.path, content=body, headers=dict(self.headers))
                self.send_response(response.status_code)
                self.end_headers()
                self.wfile.write(response.content)

            def log_message(self, format: str, *args: object) -> None:
                pass

        class Receiver:
            def __init__(self) -> None:
                self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
                self.url = f'http://127.0.0.1:{self.server.server_port}'
                self.deliveries = deliveries

        relay = Receiver()
        worker = Thread(target=relay.server.serve_forever, kwargs={'poll_interval': 0.01})
        worker.start()
        try:
            yield relay
        finally:
            relay.server.shutdown()
            relay.server.server_close()
            worker.join(timeout=5)


def test_walkthrough(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    codex, credential, args = install
    prompts: list[tuple[str, str]] = []

    def answer(prompt: str = '') -> str:
        context = capsys.readouterr().out + prompt
        reply = (
            'no'
            if 'wait' in prompt.lower()
            else ('user' if 'who' in prompt.lower() and 'review' in prompt.lower() else 'yes')
        )
        prompts.append((context, reply))
        return reply

    monkeypatch.setattr('builtins.input', answer)
    # No event is sent until after the first run times out. The next run must
    # recover the same probe rather than minting a fresh marker.
    status = cli.main([*args, '--verify'])
    assert credential.is_file() and (codex / 'hooks.json').is_file()
    assert status != 0
    pending = ''.join(context for context, _ in prompts) + capsys.readouterr().out
    with capsys.disabled():
        print(pending)
    assert 'pending' in pending.lower()
    marker_match = re.search(r'brain-dongle approval test ([A-Za-z0-9_-]+)', pending)
    assert marker_match is not None
    marker = marker_match.group(1)
    hooks = json.loads((codex / 'hooks.json').read_text())['hooks']
    hook = hooks['PermissionRequest'][0]['hooks'][0]['command']
    fake_codex = Path(os.environ['PATH'].split(os.pathsep)[0]) / 'codex'
    fake_codex.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo codex-cli 0.178.0; else exec sh -c "$1"; fi\n'
    )
    fake_codex.chmod(0o700)
    event = {
        'hook_event_name': 'PermissionRequest',
        'tool_name': 'Bash',
        'tool_input': {'command': f"printf 'brain-dongle approval test {marker}\\n'"},
        'tool_use_id': 'synthetic-call',
        'session_id': 'synthetic-session',
        'turn_id': 'synthetic-turn',
        'cwd': str(project),
    }
    result = subprocess.run(
        [str(fake_codex), hook], input=json.dumps(event), text=True, capture_output=True, check=True, timeout=15
    )
    assert not result.stdout.strip() or json.loads(result.stdout) == {}
    before_confirmations = len(prompts)
    assert cli.main([*args, '--verify']) == 0
    completed = ''.join(context for context, _ in prompts[before_confirmations:]) + capsys.readouterr().out
    assert 'Run `printf ' not in completed
    assert str(project) in completed and 'example.test/org/demo' in completed
    confirmations = prompts[before_confirmations:]
    assert any(reply == 'user' for _, reply in confirmations)
    assert sum(reply == 'yes' for _, reply in confirmations) >= 2
    assert 'trust' in completed.lower() and 'observ' in completed.lower()
    print(completed)
    assert 'scored' in completed.lower() and 'observe' in completed.lower()
    assert 'ready' in completed.lower() and 'live' in completed.lower()
    assert 'does not prove' in completed.lower() and 'human' in completed.lower()
    assert credential.read_text().strip() not in completed
    row = db.execute('select probabilities, error from decision_predictions').fetchone()
    assert row is not None and row[0] and row[1] is None
    trust = db.execute('select host, common_dir, remote, observe, live_since from approval_projects').fetchall()
    assert len(trust) == 1 and trust[0][0] == 'demo' and trust[0][3] and trust[0][4] is None
    assert db.execute('select count(*) from approval_click_events').fetchone() == (0,)
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in codex.iterdir() if p.is_file()}
    assert cli.main([*args, '--verify']) == 0
    rerun = capsys.readouterr().out
    print(rerun)
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in codex.iterdir() if p.is_file()} == before
    assert db.execute('select host, common_dir, remote, observe, live_since from approval_projects').fetchall() == trust
    assert db.execute('select count(*) from decision_cases').fetchone() == (1,)
    print('Rerun preserved project state; no click proof or automatic allow')


def begin_probe(install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str]) -> tuple[str, str]:
    codex, credential, args = install
    status = cli.main([*args, '--verify'])
    assert credential.is_file() and (codex / 'hooks.json').is_file()
    assert status != 0
    output = capsys.readouterr().out
    assert 'pending' in output.lower()
    match = re.search(r'brain-dongle approval test ([A-Za-z0-9_-]+)', output)
    assert match is not None
    hooks = json.loads((codex / 'hooks.json').read_text())['hooks']
    return match.group(1), hooks['PermissionRequest'][0]['hooks'][0]['command']


def send_hook(hook: str, project: Path, marker: str, *, host: str = 'demo', call_id: str = 'synthetic-call') -> None:
    event = {
        'hook_event_name': 'PermissionRequest',
        'tool_name': 'Bash',
        'tool_input': {'command': f"printf 'brain-dongle approval test {marker}\\n'"},
        'tool_use_id': call_id,
        'session_id': 'synthetic-session',
        'turn_id': 'synthetic-turn',
        'cwd': str(project),
    }
    hook = hook.replace('BDONGLE_APPROVAL_HOST=demo', f'BDONGLE_APPROVAL_HOST={host}')
    result = subprocess.run(
        ['sh', '-c', hook], input=json.dumps(event), text=True, capture_output=True, check=True, timeout=15
    )
    assert result.returncode == 0
    assert not result.stdout.strip() or json.loads(result.stdout) == {}


@pytest.mark.parametrize('mismatch', ['marker', 'project', 'host', 'model-error'])
def test_unmatched_or_unscored_probe_stays_pending(
    mismatch: str,
    install: tuple[Path, Path, list[str]],
    project: Path,
    tmp_path: Path,
    fake: FakeSystemOne,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker, hook = begin_probe(install, capsys)
    target = project
    if mismatch == 'marker':
        marker += '-other'
    elif mismatch == 'project':
        target = tmp_path / 'other-project'
        target.mkdir()
        subprocess.run(['git', 'init', '-q', str(target)], check=True, timeout=5)
    elif mismatch == 'model-error':
        fake.errors['POST'] = (503, b'')
    send_hook(hook, target, marker, host='other' if mismatch == 'host' else 'demo')
    assert cli.main([*install[2], '--verify']) != 0
    output = capsys.readouterr().out.lower()
    assert 'pending' in output or 'failed' in output
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    assert 'synthetic-secret-value' not in output


def test_declined_trust_leaves_project_unchanged(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    monkeypatch.setattr('builtins.input', lambda *_: 'no')
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_changed_remote_invalidates_pending_probe(
    install: tuple[Path, Path, list[str]], project: Path, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    subprocess.run(
        ['git', '-C', str(project), 'remote', 'set-url', 'origin', 'https://example.test/other/repo.git'],
        check=True,
        timeout=5,
    )
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_onboarding_documents_setup_and_limits() -> None:
    root = Path(__file__).resolve().parents[1]
    guide = (root / 'docs' / 'onboarding.md').read_text().lower()
    assert all(word in guide for word in ('approvals setup', '/hooks', 'trust', 'retry', 'remote', 'undo'))
    for path in ('AGENTS.md', 'docs/code-ryan-cli.md'):
        assert 'onboarding.md' in (root / path).read_text()


def test_reenrollment_invalidates_probe(
    install: tuple[Path, Path, list[str]], project: Path, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import approval_hosts

    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    replacement = 'z' * 43
    db.execute(
        'update approval_hosts set credential_hash=%s where host=%s', (approval_hosts.digest(replacement), 'demo')
    )
    db.commit()
    install[1].unlink()
    approval_hosts.write_credential(install[1], replacement)
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_old_case_does_not_complete_probe(
    install: tuple[Path, Path, list[str]], project: Path, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    db.execute("update decision_events set created_at = clock_timestamp() - interval '1 day'")
    db.execute("update decision_cases set created_at = clock_timestamp() - interval '1 day'")
    db.commit()
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_unknown_reviewer_cannot_finish(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    monkeypatch.setattr('builtins.input', lambda *_: 'unknown')
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_auto_review_report_cannot_finish(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    answers = iter(['yes', 'yes', 'auto_review'])
    monkeypatch.setattr('builtins.input', lambda *_: next(answers, 'auto_review'))
    assert cli.main([*install[2], '--verify']) != 0
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


def test_existing_live_mode_is_not_changed(
    install: tuple[Path, Path, list[str]], project: Path, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle.approval_hosts import discover_project

    marker, hook = begin_probe(install, capsys)
    identity = discover_project(str(project))
    assert identity is not None
    db.execute(
        'insert into approval_projects (host, common_dir, remote, observe, live_since) '
        'values (%s, %s, %s, true, clock_timestamp())',
        ('demo', identity.common_dir, identity.remote),
    )
    db.commit()
    before = db.execute('select observe, live_since from approval_projects').fetchall()
    send_hook(hook, project, marker)
    assert cli.main([*install[2], '--verify']) != 0
    output = capsys.readouterr().out.lower()
    assert 'already live' in output and 'brain-dongle approval test' not in output
    assert db.execute('select observe, live_since from approval_projects').fetchall() == before


def test_help_points_to_local_setup(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(['approvals', 'setup', '--help'])
    assert result.value.code == 0
    help_text = capsys.readouterr().out.lower()
    guide = (Path(__file__).resolve().parents[1] / 'docs' / 'onboarding.md').read_text().lower()
    assert '--preview' in help_text and '--preview' in guide
    assert '--print-only' in help_text and '--print-only' in guide


def test_duplicate_delivery_does_not_create_second_case(
    install: tuple[Path, Path, list[str]],
    project: Path,
    receiver: ReceiverView,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    # Replay the bytes and authentication headers emitted by the real hook.
    body, headers = receiver.deliveries[-1]
    request = urllib.request.Request(receiver.url + '/approve', data=body, headers=headers, method='POST')
    with urllib.request.urlopen(request, timeout=5) as response:
        assert response.status == 200
    assert db.execute('select count(*) from decision_cases').fetchone() == (1,)
    assert db.execute('select count(*) from decision_predictions').fetchone() == (1,)


def test_delayed_prediction_is_pending_until_final(
    install: tuple[Path, Path, list[str]],
    project: Path,
    fake: FakeSystemOne,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    marker, hook = begin_probe(install, capsys)
    from brain_dongle import approval_verify

    fake.requests.clear()
    original_reply = fake.reply

    def delayed_reply(body: dict[str, Any]) -> dict[str, Any]:
        fake.release.wait(5)
        return original_reply(body)

    fake.reply = delayed_reply
    monkeypatch.setattr(approval_verify, 'WAIT_SECONDS', 0.05)
    worker = Thread(target=send_hook, args=(hook, project, marker))
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while not any(method == 'POST' for method, _, _ in fake.requests) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert any(method == 'POST' for method, _, _ in fake.requests)
        assert cli.main([*install[2], '--verify']) != 0
        pending = capsys.readouterr().out
        assert 'waiting' in pending.lower() and 'scor' in pending.lower()
        assert 'no need to send' in pending.lower()
        assert 'Run `printf ' not in pending
        assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    finally:
        fake.release.set()
        worker.join(timeout=15)
        assert not worker.is_alive()
    assert cli.main([*install[2], '--verify']) == 0


@pytest.mark.parametrize('failure', ['duplicate', 'model-error'])
def test_terminal_probe_failure_allows_fresh_retry(
    failure: str,
    install: tuple[Path, Path, list[str]],
    project: Path,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker, hook = begin_probe(install, capsys)
    if failure == 'model-error':
        fake.errors['POST'] = (503, b'')
    send_hook(hook, project, marker)
    if failure == 'duplicate':
        send_hook(hook, project, marker)
    assert cli.main([*install[2], '--verify']) != 0
    output = capsys.readouterr().out.lower()
    assert 'retry' in output and ('multiple' in output if failure == 'duplicate' else 'failed' in output)
    fake.errors.clear()
    new_marker, _ = begin_probe(install, capsys)
    assert new_marker != marker
