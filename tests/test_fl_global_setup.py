"""Acceptance checks for global approval installation."""

import json
import subprocess
import time
from pathlib import Path
from threading import Thread

import psycopg
import pytest

from brain_dongle import cli
from tests import test_fl_verify
from tests.fakesystemone import FakeSystemOne
from tests.test_fl_install import file_snapshot

pytest_plugins = ('tests.test_fl_verify',)
receiver = test_fl_verify.receiver


def test_outside_git_installs_and_waits(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex, credential, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert cli.main(args) == 0
    output = capsys.readouterr().out.lower()
    assert 'installed' in output and 'waiting' in output
    assert credential.is_file()
    assert 'PermissionRequest' in json.loads((codex / 'hooks.json').read_text())['hooks']
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    before = file_snapshot(codex)
    state_before = file_snapshot(credential.parent)
    monkeypatch.setattr('builtins.input', lambda *_: pytest.fail('unchanged rerun asked a question'))
    assert cli.main(args) == 0
    assert file_snapshot(codex) == before
    assert cli.main([*args, '--status']) == 0
    assert 'waiting' in capsys.readouterr().out.lower()
    assert file_snapshot(credential.parent) == state_before


@pytest.mark.parametrize('target', ['credential', 'codex'])
def test_checkout_without_origin_protects_project_paths(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    monkeypatch: pytest.MonkeyPatch,
    target: str,
) -> None:
    subprocess.run(['git', '-C', str(project), 'remote', 'remove', 'origin'], check=True, timeout=5)
    before = file_snapshot(project)
    args = install[2].copy()
    if target == 'credential':
        args[args.index('--credential-file') + 1] = str(project / 'secret.token')
    else:
        monkeypatch.setenv('CODEX_HOME', str(project / 'settings'))
    assert cli.main(args) != 0
    assert file_snapshot(project) == before
    assert db.execute('select count(*) from approval_hosts').fetchone() == (0,)


def test_checkout_without_origin_can_install(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    subprocess.run(['git', '-C', str(project), 'remote', 'remove', 'origin'], check=True, timeout=5)
    before = file_snapshot(project)
    assert cli.main(install[2]) == 0
    assert file_snapshot(project) == before
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    assert 'waiting' in capsys.readouterr().out.lower()


def test_project_override_does_not_block_global_install(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (project / '.codex' / 'config.toml').write_text('approvals_reviewer = "auto_review"\n')
    before = file_snapshot(project)
    assert cli.main(install[2]) == 0
    assert file_snapshot(project) == before
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    output = capsys.readouterr().out.lower()
    assert 'manual' in output and 'waiting' in output


def test_walkthrough(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_fl_verify import send_hook

    codex, _, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert cli.main(args) == 0
    print(capsys.readouterr().out)
    hook = json.loads((codex / 'hooks.json').read_text())['hooks']['PermissionRequest'][0]['hooks'][0]['command']
    send_hook(hook, outside, 'synthetic-normal-request')
    assert cli.main([*args, '--status']) == 0
    output = capsys.readouterr().out
    print(output)
    assert 'deliv' in output.lower() and 'scor' in output.lower()
    assert 'synthetic-normal-request' not in output
    monkeypatch.chdir(project)
    probe = install[1].with_name(install[1].name + '.probe.json')
    failures: list[BaseException] = []

    def send_guided_request() -> None:
        deadline = time.monotonic() + 15
        while not probe.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            marker = json.loads(probe.read_text())['marker']
            send_hook(hook, project, marker, call_id='guided-call')
        except (OSError, ValueError, KeyError, AssertionError, subprocess.SubprocessError) as exc:
            failures.append(exc)

    worker = Thread(target=send_guided_request)
    worker.start()
    try:
        assert cli.main([*args, '--verify']) == 0
    finally:
        worker.join(timeout=20)
    assert not worker.is_alive() and not failures
    output = capsys.readouterr().out
    print(output)
    assert 'scored' in output.lower()


def test_status_ignores_old_other_host_and_previous_enrollment(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from brain_dongle import approval_hosts
    from tests.test_fl_verify import send_hook

    codex, _, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert cli.main(args) == 0
    capsys.readouterr()
    hook = json.loads((codex / 'hooks.json').read_text())['hooks']['PermissionRequest'][0]['hooks'][0]['command']
    send_hook(hook, outside, 'synthetic-ignored')
    db.execute("update decision_events set created_at = clock_timestamp() - interval '1 day'")
    db.commit()
    assert cli.main([*args, '--status']) == 0
    assert 'waiting' in capsys.readouterr().out.lower()
    db.execute(
        "insert into approval_hosts(host, credential_hash) values ('other', %s)", (approval_hosts.digest('z' * 43),)
    )
    db.execute("update decision_events set host = 'other', created_at = clock_timestamp()")
    db.commit()
    assert cli.main([*args, '--status']) == 0
    assert 'waiting' in capsys.readouterr().out.lower()
    db.execute("update decision_events set host = 'demo', created_at = clock_timestamp() - interval '1 second'")
    db.execute("update approval_hosts set enrolled_at = clock_timestamp() where host = 'demo'")
    db.commit()
    assert cli.main([*args, '--status']) == 0
    assert 'waiting' in capsys.readouterr().out.lower()


def test_status_reports_failed_prediction_without_request_content(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_fl_verify import send_hook

    codex, _, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert cli.main(args) == 0
    capsys.readouterr()
    hook = json.loads((codex / 'hooks.json').read_text())['hooks']['PermissionRequest'][0]['hooks'][0]['command']
    fake.errors['POST'] = (503, b'')
    send_hook(hook, outside, 'synthetic-secret-value')
    assert cli.main([*args, '--status']) == 0
    output = capsys.readouterr().out.lower()
    assert 'deliv' in output and 'fail' in output
    assert 'synthetic-secret-value' not in output


def test_verify_timeout_can_continue_until_score(
    install: tuple[Path, Path, list[str]],
    project: Path,
    fake: FakeSystemOne,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from brain_dongle import approval_verify
    from tests.test_fl_verify import send_hook

    codex, credential, args = install
    monkeypatch.setattr(approval_verify, 'WAIT_SECONDS', 0.05)
    probe = credential.with_name(credential.name + '.probe.json')
    wait_questions: list[str] = []
    fake.release.clear()
    original_reply = fake.reply

    def delayed(body: dict) -> dict:
        fake.release.wait(10)
        return original_reply(body)

    fake.reply = delayed

    def answer(prompt: str = '') -> str:
        if 'wait' in prompt.lower():
            wait_questions.append(prompt)
            deadline = time.monotonic() + 5
            while not any(method == 'POST' for method, _, _ in fake.requests) and time.monotonic() < deadline:
                time.sleep(0.01)
            fake.release.set()
            return 'yes' if len(wait_questions) < 5 else 'no'
        return 'user' if 'who' in prompt.lower() else 'yes'

    monkeypatch.setattr('builtins.input', answer)
    errors: list[BaseException] = []

    def deliver() -> None:
        deadline = time.monotonic() + 10
        while not probe.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            marker = json.loads(probe.read_text())['marker']
            hook = json.loads((codex / 'hooks.json').read_text())['hooks']['PermissionRequest'][0]['hooks'][0][
                'command'
            ]
            send_hook(hook, project, marker, call_id='guided-call')
        except (OSError, ValueError, KeyError, AssertionError, subprocess.SubprocessError) as exc:
            errors.append(exc)

    worker = Thread(target=deliver)
    worker.start()
    try:
        assert cli.main([*args, '--verify']) == 0
    finally:
        fake.release.set()
        worker.join(timeout=15)
    assert not worker.is_alive() and not errors
    assert wait_questions
    output = capsys.readouterr().out.lower()
    assert 'waiting' in output and 'scor' in output
    assert 'start verification' not in output


@pytest.mark.parametrize('answer', ['no', 'unsure'])
def test_guided_check_does_not_infer_human_decision(
    install: tuple[Path, Path, list[str]],
    project: Path,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    answer: str,
) -> None:
    from tests.test_fl_verify import begin_probe, send_hook

    marker, hook = begin_probe(install, capsys)
    send_hook(hook, project, marker)
    questions: list[str] = []

    def respond(prompt: str = '') -> str:
        questions.append(prompt)
        if 'prompt' in prompt.lower():
            return answer
        return 'no'

    monkeypatch.setattr('builtins.input', respond)
    cli.main([*install[2], '--verify'])
    output = capsys.readouterr().out.lower()
    assert any('prompt' in question.lower() for question in questions)
    assert 'human' in output or 'manual' in output
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)


@pytest.mark.parametrize('interrupted', [False, True])
def test_repair_requires_new_request(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interrupted: bool,
) -> None:
    from brain_dongle import approval_verify
    from tests.test_fl_verify import send_hook

    codex, _, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    assert cli.main(args) == 0
    hooks_path = codex / 'hooks.json'
    hooks = json.loads(hooks_path.read_text())
    hook = hooks['hooks']['PermissionRequest'][0]['hooks'][0]['command']
    send_hook(hook, outside, 'synthetic-before-repair')
    assert cli.main(args) == 0
    assert 'scored' in capsys.readouterr().out.lower()
    hooks['hooks']['PermissionRequest'] = []
    hooks_path.write_text(json.dumps(hooks))
    if interrupted:
        with monkeypatch.context() as fault:

            def fail_refresh(*args: object, **kwargs: object) -> None:
                raise OSError('synthetic interruption after hook install')

            fault.setattr(approval_verify, 'global_status', fail_refresh)
            assert cli.main(args) != 0
    assert cli.main(args) == 0
    output = capsys.readouterr().out.lower()
    assert 'waiting' in output and 'scored prediction available' not in output
    send_hook(hook, outside, 'synthetic-after-repair', call_id='after-repair')
    assert cli.main([*args, '--status']) == 0
    assert 'scored prediction available' in capsys.readouterr().out.lower()


def test_verify_outside_git_stops_before_any_edits_or_questions(
    install: tuple[Path, Path, list[str]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    db: psycopg.Connection,
) -> None:
    codex, credential, args = install
    outside = tmp_path / 'outside'
    outside.mkdir()
    monkeypatch.chdir(outside)
    before = file_snapshot(codex)
    monkeypatch.setattr('builtins.input', lambda *_: pytest.fail('asked before checking checkout'))
    assert cli.main([*args, '--verify']) != 0
    output = capsys.readouterr().out.lower()
    assert 'checkout' in output and 'setup' in output
    assert file_snapshot(codex) == before and not credential.exists()
    assert db.execute('select count(*) from approval_hosts').fetchone() == (0,)
