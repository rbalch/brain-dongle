"""Acceptance checks for resumable local approval setup."""

import json
import os
import stat
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_fl_preflight import Receiver

pytest_plugins = ('tests.test_fl_preflight',)


@pytest.fixture
def install(
    project: Path,
    cli_env: CliEnv,
    receiver: Receiver,
    fake: FakeSystemOne,
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[Path, Path, list[str]]:
    (project / '.codex' / 'config.toml').unlink()
    codex = Path.home() / '.codex'
    hooks = codex / 'hooks.json'
    hooks.write_text(
        json.dumps({'hooks': {'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo hello'}]}]}})
    )
    (codex / 'config.toml').write_text('# keep this comment\n[features]\nexample = true\n')
    cli_env.config.write_text(
        f'approvals_enabled = true\ndecision_url = "{fake.url}"\ndecision_model = "synthetic-model"\n'
    )
    receiver.status = 401
    monkeypatch.setattr('socket.gethostname', lambda: 'demo')
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr('builtins.input', lambda prompt='': 'user' if 'who' in prompt.lower() else 'yes')
    credential = cli_env.root / 'credentials' / 'demo.token'
    return codex, credential, ['approvals', 'setup', '--credential-file', str(credential), '--url', receiver.url]


def hosts(db: psycopg.Connection) -> int:
    row = db.execute('select count(*) from approval_hosts').fetchone()
    assert row is not None
    return row[0]


def test_walkthrough(
    install: tuple[Path, Path, list[str]], db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    codex, credential, args = install
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    output = capsys.readouterr().out
    data = json.loads((codex / 'hooks.json').read_text())['hooks']
    assert len(data['SessionStart']) == 1
    assert len(data['PreToolUse']) == len(data['PermissionRequest']) == 1
    config = (codex / 'config.toml').read_text()
    assert config.index('approvals_reviewer = "user"') < config.index('[features]')
    assert '# keep this comment' in config
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600
    assert credential.read_text().strip() not in output
    assert 'pending' in output.lower()
    print('PreToolUse: 1; PermissionRequest: 1; root reviewer: user; token: private; verification: pending')
    before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in codex.iterdir() if p.is_file()}
    assert hosts(db) == 1
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    assert {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in codex.iterdir() if p.is_file()} == before
    assert hosts(db) == 1
    print('Second run: zero changes; no extra backups')


@pytest.fixture
def concurrent_edit(monkeypatch: pytest.MonkeyPatch, install: tuple[Path, Path, list[str]]) -> list[Path]:
    codex, _, _ = install
    targets = {codex / 'hooks.json', codex / 'config.toml'}
    original_replace = os.replace
    edited: list[Path] = []

    def replace(
        src: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        dst: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        **kwargs: int | None,
    ) -> None:
        target = Path(os.fsdecode(dst))
        original_replace(src, dst, **kwargs)
        if target in targets and not edited:
            other = next(path for path in targets if path != target)
            other.write_text('competing edit\n')
            edited.append(other)

    monkeypatch.setattr(os, 'replace', replace)
    return edited


def test_parallel_edit_survives(install: tuple[Path, Path, list[str]], concurrent_edit: list[Path]) -> None:
    _, _, args = install
    assert cli.main(args) != 0
    assert len(concurrent_edit) == 1
    assert concurrent_edit[0].read_text() == 'competing edit\n'


def test_failed_second_write_can_resume(
    install: tuple[Path, Path, list[str]], db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex, _, args = install
    original = os.replace
    calls = 0

    def replace(
        src: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        dst: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        **kwargs: int | None,
    ) -> None:
        nonlocal calls
        if Path(os.fsdecode(dst)) in {codex / 'hooks.json', codex / 'config.toml'}:
            calls += 1
        if calls == 2:
            raise OSError('synthetic replacement failure')
        original(src, dst, **kwargs)

    with monkeypatch.context() as fault:
        fault.setattr(os, 'replace', replace)
        assert cli.main(args) != 0
    backups = [p for p in codex.iterdir() if 'backup' in p.name or '.bak' in p.name]
    assert backups and all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in backups)
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    assert hosts(db) == 1
    data = json.loads((codex / 'hooks.json').read_text())['hooks']
    assert len(data['PreToolUse']) == len(data['PermissionRequest']) == 1


def file_snapshot(root: Path) -> dict[str, bytes]:
    return {str(path.relative_to(root)): path.read_bytes() for path in root.rglob('*') if path.is_file()}


@pytest.mark.parametrize('bad', ['json', 'json-duplicate', 'toml', 'toml-duplicate', 'symlink'])
def test_invalid_config_is_not_changed(
    install: tuple[Path, Path, list[str]], tmp_path: Path, bad: str, capsys: pytest.CaptureFixture[str]
) -> None:
    codex, credential, args = install
    hooks = codex / 'hooks.json'
    config = codex / 'config.toml'
    if bad == 'json':
        hooks.write_text('{')
    elif bad == 'json-duplicate':
        hooks.write_text('{"hooks": {}, "hooks": {}}')
    elif bad == 'toml':
        config.write_text('[broken\n')
    elif bad == 'toml-duplicate':
        config.write_text('approvals_reviewer = "user"\napprovals_reviewer = "user"\n')
    else:
        outside = tmp_path / 'outside'
        outside.write_text('untouched\n')
        hooks.unlink()
        hooks.symlink_to(outside)
    before = file_snapshot(codex)
    assert cli.main(args) != 0
    assert file_snapshot(codex) == before
    assert not credential.exists()
    output = capsys.readouterr()
    assert any(
        word in (output.out + output.err).lower() for word in ('invalid', 'malformed', 'duplicate', 'symlink', 'unsafe')
    )


@pytest.mark.parametrize('choice', ['decline', 'noninteractive'])
def test_no_write_without_confirmation(
    install: tuple[Path, Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
    choice: str,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex, credential, args = install
    if choice == 'decline':
        monkeypatch.setattr('builtins.input', lambda *_: 'no')
    else:
        monkeypatch.setattr('sys.stdin.isatty', lambda: False)
        monkeypatch.setattr('builtins.input', lambda *_: pytest.fail('noninteractive setup prompted'))
    before = file_snapshot(codex)
    assert cli.main(args) != 0
    assert file_snapshot(codex) == before
    assert not credential.exists()
    assert hosts(db) == 0
    output = capsys.readouterr()
    assert any(
        word in (output.out + output.err).lower() for word in ('cancel', 'declin', 'interactive', 'terminal', 'confirm')
    )


@pytest.mark.parametrize('broken', ['missing-file', 'missing-row', 'mismatch', 'unsafe'])
def test_broken_enrollment_is_not_rotated(
    install: tuple[Path, Path, list[str]], db: psycopg.Connection, broken: str, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import approval_hosts

    codex, credential, args = install
    token = 'a' * 43
    if broken != 'missing-row':
        db.execute(
            'insert into approval_hosts (host, credential_hash) values (%s, %s)', ('demo', approval_hosts.digest(token))
        )
        db.commit()
    if broken != 'missing-file':
        approval_hosts.write_credential(credential, 'b' * 43 if broken == 'mismatch' else token)
        if broken == 'unsafe':
            credential.chmod(0o644)
    before_files = file_snapshot(codex)
    before_token = credential.read_bytes() if credential.exists() else None
    before_count = hosts(db)
    assert cli.main(args) != 0
    output = capsys.readouterr()
    assert token not in output.out + output.err
    assert any(word in (output.out + output.err).lower() for word in ('credential', 'enroll', 'token'))
    assert file_snapshot(codex) == before_files
    assert (credential.read_bytes() if credential.exists() else None) == before_token
    assert hosts(db) == before_count


def test_scripted_remote_setup_still_prints_hooks(
    install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    codex, credential, args = install
    before = file_snapshot(codex)
    assert cli.main([*args, '--host', 'remote', '--client', 'codex']) == 0
    output = capsys.readouterr().out
    assert 'PreToolUse' in output and 'PermissionRequest' in output
    assert file_snapshot(codex) == before
    assert not credential.exists()


def test_missing_files_are_created_in_custom_codex_home(
    install: tuple[Path, Path, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, credential, args = install
    custom = tmp_path / 'custom-codex'
    monkeypatch.setenv('CODEX_HOME', str(custom))
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    assert (custom / 'hooks.json').is_file() and (custom / 'config.toml').is_file()
    assert stat.S_IMODE(credential.stat().st_mode) == 0o600


def test_preserves_unrelated_hooks_and_project_files(install: tuple[Path, Path, list[str]], project: Path) -> None:
    codex, _, args = install
    hooks = codex / 'hooks.json'
    unrelated = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo bdongle'}]}
    original = {
        'hooks': {
            'SessionStart': [{'hooks': [{'type': 'command', 'command': 'echo start'}]}],
            'PreToolUse': [unrelated],
        }
    }
    hooks.write_text(json.dumps(original))
    before_project = file_snapshot(project)
    before_hooks = hooks.read_bytes()
    before_config = (codex / 'config.toml').read_bytes()
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    result = json.loads(hooks.read_text())['hooks']
    assert result['SessionStart'] == original['hooks']['SessionStart']
    assert result['PreToolUse'][0] == unrelated
    assert file_snapshot(project) == before_project
    backups = [p for p in codex.iterdir() if 'backup' in p.name or '.bak' in p.name]
    contents = [p.read_bytes() for p in backups]
    assert before_hooks in contents and before_config in contents
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in backups)


def test_existing_enrollment_is_reused(
    install: tuple[Path, Path, list[str]], db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import approval_hosts

    _, credential, args = install
    token = 'a' * 43
    approval_hosts.write_credential(credential, token)
    db.execute(
        'insert into approval_hosts (host, credential_hash) values (%s, %s)', ('demo', approval_hosts.digest(token))
    )
    db.commit()
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    assert credential.read_text() == token + '\n'
    assert token not in capsys.readouterr().out
    assert hosts(db) == 1


def test_receiver_failure_blocks_install(
    install: tuple[Path, Path, list[str]],
    receiver: Receiver,
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
) -> None:
    codex, credential, args = install
    receiver.status = 404
    before = file_snapshot(codex)
    assert cli.main(args) != 0
    assert file_snapshot(codex) == before
    assert not credential.exists() and hosts(db) == 0
    output = capsys.readouterr()
    assert '404' in output.out + output.err


def test_refreshes_partial_old_nix_hook_preserving_repeated_other_hooks(
    install: tuple[Path, Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import approval_setup

    codex, credential, args = install
    monkeypatch.setattr('shutil.which', lambda _: '/nix/store/new-package/bin/bdongle')
    current = approval_setup.hook_command('demo', credential, args[-1], True)
    old = current.replace('/nix/store/new-package/bin/bdongle', '/nix/store/old-package/bin/bdongle')
    unrelated = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': 'echo other'}]}
    owned = {'matcher': 'Bash', 'hooks': [{'type': 'command', 'command': old, 'timeout': 3}]}
    hooks = codex / 'hooks.json'
    hooks.write_text(json.dumps({'hooks': {'PreToolUse': [unrelated, owned, unrelated]}}))
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    result = json.loads(hooks.read_text())['hooks']
    assert result['PreToolUse'][0] == unrelated and result['PreToolUse'][2] == unrelated
    assert result['PreToolUse'][1]['hooks'][0]['command'] == current
    assert len(result['PreToolUse']) == 3 and len(result['PermissionRequest']) == 1


def test_project_override_offers_session_action_without_changing_project_or_global_reviewer(
    install: tuple[Path, Path, list[str]], project: Path, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    codex, _, args = install
    local = project / '.codex' / 'config.toml'
    local.write_text('approvals_reviewer = "auto_review"\n')
    before_project = file_snapshot(project)
    before_config = (codex / 'config.toml').read_bytes()
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    output = capsys.readouterr().out.lower()
    assert 'session' in output and 'auto_review' in output
    assert file_snapshot(project) == before_project
    assert (codex / 'config.toml').read_bytes() == before_config
    assert db.execute('select count(*) from approval_projects').fetchone() == (0,)
    assert 'telemetry' not in output and 'removal' not in output


def test_declining_reviewer_edit_preserves_config(
    install: tuple[Path, Path, list[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    codex, _, args = install
    answers = iter(['yes', 'no'])
    monkeypatch.setattr('builtins.input', lambda *_: next(answers, 'no'))
    before = (codex / 'config.toml').read_bytes()
    assert cli.main(args) != 0  # Installation is pending until a scored observation is verified.
    assert (codex / 'config.toml').read_bytes() == before
    assert 'PermissionRequest' in json.loads((codex / 'hooks.json').read_text())['hooks']


def test_swapped_symlink_does_not_copy_foreign_file(
    install: tuple[Path, Path, list[str]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    codex, credential, args = install
    target = codex / 'hooks.json'
    foreign = tmp_path / 'foreign'
    foreign.write_text('synthetic private content')
    original = os.open
    swapped: list[bool] = []

    def open_file(
        path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
        flags: int,
        mode: int = 0o777,
        *,
        dir_fd: int | None = None,
    ) -> int:
        if Path(os.fsdecode(path)) == target and flags & os.O_NOFOLLOW and not swapped:
            target.unlink()
            target.symlink_to(foreign)
            swapped.append(True)
        return original(path, flags, mode, dir_fd=dir_fd)

    monkeypatch.setattr(os, 'open', open_file)
    assert cli.main(args) != 0
    assert swapped and foreign.read_text() == 'synthetic private content'
    assert not credential.exists()
    assert all(b'synthetic private content' not in p.read_bytes() for p in codex.glob('*.backup-*'))


@pytest.mark.parametrize('kind', ['credential', 'credential-alias', 'codex-home', 'codex-alias', 'git-common'])
def test_rejects_paths_in_checkout(
    install: tuple[Path, Path, list[str]],
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    db: psycopg.Connection,
    kind: str,
) -> None:
    codex, _, args = install
    before = file_snapshot(project)
    if kind in ('credential', 'credential-alias', 'git-common'):
        base = project / '.git' if kind == 'git-common' else project
        if kind == 'credential-alias':
            base = tmp_path / 'alias'
            base.symlink_to(project, target_is_directory=True)
        args[args.index('--credential-file') + 1] = str(base / 'private.token')
    else:
        base = project / 'settings'
        if kind == 'codex-alias':
            base = tmp_path / 'settings-alias'
            base.symlink_to(project, target_is_directory=True)
        monkeypatch.setenv('CODEX_HOME', str(base))
    assert cli.main(args) != 0
    assert file_snapshot(project) == before
    assert not (project / 'private.token').exists()
    assert not (project / '.git' / 'private.token').exists()
    assert hosts(db) == 0
    assert (codex / 'hooks.json').exists()


def test_print_only_invalid_url_is_safe(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['approvals', 'setup', '--print-only', '--url', 'http://example.test']) != 0
    output = capsys.readouterr()
    assert 'invalid' in output.err.lower() and 'traceback' not in output.err.lower()
