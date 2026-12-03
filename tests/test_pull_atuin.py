import os
import shutil
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import psycopg
import pytest

from brain_dongle import cli, pull
from tests.conftest import CliEnv
from tests.test_pull import FAKESSH, attempts, beat, fakessh, home, make_home, needs_user, write_config

# Pytest fixtures this module takes from tests.test_pull; naming them keeps the imports in use.
FIXTURES = (fakessh, home)

DDL = """
CREATE TABLE history (
  id text primary key, timestamp integer not null, duration integer not null,
  exit integer not null, command text not null, cwd text not null,
  session text not null, hostname text not null, deleted_at integer,
  unique(timestamp, cwd, command))
"""
BASE_NS = 1_764_633_600_000_000_000


def add_rows(conn: sqlite3.Connection, start: int, count: int) -> None:
    for i in range(start, start + count):
        conn.execute(
            'insert into history values (?, ?, 1000000, 0, ?, "/tmp/a", "sess", "boxA:alice", null)',
            (f'c{i}', BASE_NS + i * 1_000_000_000, f'echo command number {i} ' * 3),
        )
    conn.commit()


def make_atuin_wal(path: Path, rows: int = 3) -> sqlite3.Connection:
    """A WAL-mode history.db with `rows` checkpointed rows and one more only in the WAL.

    The returned connection stays open, so the WAL is never folded into history.db.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute('pragma journal_mode=wal')
    conn.execute('pragma wal_autocheckpoint=0')
    conn.execute(DDL)
    add_rows(conn, 0, rows)
    conn.execute('pragma wal_checkpoint(truncate)')
    add_rows(conn, rows, 1)
    return conn


def make_atuin_plain(path: Path, rows: int = 3, page_size: int = 4096) -> None:
    """A closed, checkpointed history.db (no -wal or -shm file left)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute(f'pragma page_size={page_size}')
    conn.execute('pragma journal_mode=wal')
    conn.execute(DDL)
    add_rows(conn, 0, rows)
    conn.execute('pragma wal_checkpoint(truncate)')
    conn.close()
    assert sorted(p.name for p in path.parent.iterdir()) == ['history.db']


def ids(path: Path) -> list[str]:
    conn = sqlite3.connect(f'{path.as_uri()}?mode=ro&immutable=1', uri=True)
    try:
        return [r[0] for r in conn.execute('select id from history order by rowid')]
    finally:
        conn.close()


def atuin_dir(env: CliEnv, host: str = 'hostA') -> Path:
    return env.inbox / host / 'atuin'


def damage_page(path: Path) -> None:
    """Overwrite bytes inside one page of a multi-page DB: it still opens, but integrity_check fails."""
    data = bytearray(path.read_bytes())
    start = 5 * 1024 + 500
    data[start : start + 60] = b'Z' * 60
    path.write_bytes(bytes(data))


def garbage(path: Path) -> None:
    path.write_bytes(b'this is not a database\n' * 200)


def damage_staged(monkeypatch: pytest.MonkeyPatch, damage: Callable[[Path], None], times: int) -> list[int]:
    """After the atuin rsync fetches history.db, damage the staged copy on the first `times` tries."""
    real = pull.Puller.run_rsync
    done: list[int] = []

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        proc = real(self, argv)
        if '--ignore-missing-args' in argv and proc.returncode == 0 and len(done) < times:
            staged = Path(argv[-1]) / 'history.db'
            if staged.exists():
                done.append(1)
                damage(staged)
        return proc

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    return done


def test_local_snapshot_has_the_wal_row(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    source = home / '.atuin' / 'data' / 'history.db'
    writer = make_atuin_wal(source)
    before = (source.read_bytes(), source.stat().st_mtime_ns)
    try:
        assert cli.main(['pull', 'hostA']) == 0
        after = (source.read_bytes(), source.stat().st_mtime_ns)
    finally:
        writer.close()
    assert capsys.readouterr().out.strip() == 'hostA: ok (claude 1, codex 1, pi absent, atuin 1)'
    assert ids(atuin_dir(cli_env) / 'history.db') == ['c0', 'c1', 'c2', 'c3']
    assert before == after
    assert [p.name for p in atuin_dir(cli_env).iterdir()] == ['history.db']
    assert beat(cli_env, 'hostA')['sources']['atuin'] == {'status': 'ok', 'files': 1}
    assert attempts(db)[0][1] == 'ok'


def test_local_source_is_only_opened_read_only(cli_env: CliEnv, home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = home / '.atuin' / 'data' / 'history.db'
    make_atuin_plain(source, rows=3)
    write_config(cli_env, {'hostA': 'local'})
    opened: list[tuple[str, bool]] = []
    real = sqlite3.connect

    def spy(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        opened.append((str(args[0]), bool(kwargs.get('uri'))))
        return real(*args, **kwargs)

    monkeypatch.setattr(sqlite3, 'connect', spy)
    assert cli.main(['pull', 'hostA']) == 0
    on_source = [(db, uri) for db, uri in opened if str(home) in db]
    assert on_source
    for db, uri in on_source:
        assert uri
        assert db.endswith('?mode=ro')


def test_ssh_copy_has_the_wal_row(
    cli_env: CliEnv, tmp_path: Path, fakessh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_home(tmp_path)
    source = tmp_path / 'home' / '.atuin' / 'data' / 'history.db'
    writer = make_atuin_wal(source)
    (source.parent / 'key').write_text('not-for-copying')
    (source.parent / 'meta.db').write_text('not-for-copying')
    write_config(cli_env, {'hostB': 'ssh://ryan@hostb'})
    before = (source.read_bytes(), source.stat().st_mtime_ns)
    try:
        assert cli.main(['pull', 'hostB']) == 0
        assert (source.read_bytes(), source.stat().st_mtime_ns) == before
    finally:
        writer.close()
    assert capsys.readouterr().out.strip() == 'hostB: ok (claude 1, codex 1, pi absent, atuin 1)'
    inbox_dir = atuin_dir(cli_env, 'hostB')
    assert ids(inbox_dir / 'history.db') == ['c0', 'c1', 'c2', 'c3']
    assert [p.name for p in inbox_dir.iterdir()] == ['history.db']
    atuin_calls = [line for line in fakessh.read_text().splitlines() if 'history.db' in line]
    assert len(atuin_calls) == 1
    assert 'meta.db' not in atuin_calls[0]
    assert '/key' not in atuin_calls[0]


def test_ssh_without_a_wal_file(cli_env: CliEnv, tmp_path: Path, fakessh: Path) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=3)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    assert cli.main(['pull', 'hostB']) == 0
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'ok', 'files': 1}
    assert ids(atuin_dir(cli_env, 'hostB') / 'history.db') == ['c0', 'c1', 'c2']
    assert [p.name for p in atuin_dir(cli_env, 'hostB').iterdir()] == ['history.db']


def test_local_without_atuin_is_absent(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 0
    assert capsys.readouterr().out.strip() == 'hostA: ok (claude 1, codex 1, pi absent, atuin absent)'
    assert beat(cli_env, 'hostA')['sources']['atuin'] == {'status': 'absent'}
    assert not atuin_dir(cli_env).exists()
    assert attempts(db)[0][1] == 'ok'


def test_ssh_without_atuin_is_absent(
    cli_env: CliEnv, db: psycopg.Connection, tmp_path: Path, fakessh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_home(tmp_path)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    assert cli.main(['pull', 'hostB']) == 0
    assert capsys.readouterr().out.strip() == 'hostB: ok (claude 1, codex 1, pi absent, atuin absent)'
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'absent'}
    assert not atuin_dir(cli_env, 'hostB').exists()
    assert attempts(db)[0][1] == 'ok'


def test_ssh_atuin_data_dir_without_history_is_absent(
    cli_env: CliEnv, tmp_path: Path, fakessh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    home_dir = make_home(tmp_path)
    (home_dir / '.atuin' / 'data').mkdir(parents=True)
    (home_dir / '.atuin' / 'data' / 'key').write_text('not-for-copying')
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    assert cli.main(['pull', 'hostB']) == 0
    assert capsys.readouterr().out.strip().endswith('atuin absent)')
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'absent'}
    assert not atuin_dir(cli_env, 'hostB').exists()


def test_torn_copy_is_retried_once(
    cli_env: CliEnv, tmp_path: Path, fakessh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=3)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    done = damage_staged(monkeypatch, garbage, 1)
    assert cli.main(['pull', 'hostB']) == 0
    assert len(done) == 1
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'ok', 'files': 1}
    assert ids(atuin_dir(cli_env, 'hostB') / 'history.db') == ['c0', 'c1', 'c2']
    assert len([line for line in fakessh.read_text().splitlines() if 'history.db' in line]) == 2


def test_torn_copy_twice_is_an_error_and_keeps_the_old_file(
    cli_env: CliEnv,
    db: psycopg.Connection,
    tmp_path: Path,
    fakessh: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=3)
    previous = atuin_dir(cli_env, 'hostB') / 'history.db'
    make_atuin_plain(previous, rows=2)
    old_bytes = previous.read_bytes()
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    done = damage_staged(monkeypatch, garbage, 2)
    assert cli.main(['pull', 'hostB']) == 1
    assert len(done) == 2
    atuin = beat(cli_env, 'hostB')['sources']['atuin']
    assert atuin['status'] == 'error'
    assert atuin['error'].startswith('atuin copy failed integrity check') or 'not a database' in atuin['error']
    assert attempts(db)[0][1] == 'failed'
    assert capsys.readouterr().err.startswith('hostB: failed: ')
    assert previous.read_bytes() == old_bytes
    assert [p.name for p in previous.parent.iterdir()] == ['history.db']


def test_damage_helper_opens_but_fails_the_check(tmp_path: Path) -> None:
    path = tmp_path / 'history.db'
    make_atuin_plain(path, rows=150, page_size=1024)
    damage_page(path)
    conn = sqlite3.connect(path)
    try:
        assert conn.execute('pragma integrity_check').fetchone() != ('ok',)
        target = sqlite3.connect(tmp_path / 'copy.db')
        conn.backup(target)  # the copy step itself must not raise
        target.close()
    finally:
        conn.close()


def test_failed_integrity_check_is_retried_once(
    cli_env: CliEnv, tmp_path: Path, fakessh: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=150, page_size=1024)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    done = damage_staged(monkeypatch, damage_page, 1)
    assert cli.main(['pull', 'hostB']) == 0
    assert len(done) == 1
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'ok', 'files': 1}
    assert len(ids(atuin_dir(cli_env, 'hostB') / 'history.db')) == 150


def test_failed_integrity_check_twice_is_an_error(
    cli_env: CliEnv,
    db: psycopg.Connection,
    tmp_path: Path,
    fakessh: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=150, page_size=1024)
    previous = atuin_dir(cli_env, 'hostB') / 'history.db'
    make_atuin_plain(previous, rows=2)
    old_bytes = previous.read_bytes()
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    done = damage_staged(monkeypatch, damage_page, 2)
    assert cli.main(['pull', 'hostB']) == 1
    assert len(done) == 2
    atuin = beat(cli_env, 'hostB')['sources']['atuin']
    assert atuin['status'] == 'error'
    assert atuin['error'].startswith('atuin copy failed integrity check: ')
    assert attempts(db)[0][1] == 'failed'
    assert previous.read_bytes() == old_bytes


def test_rsync_error_is_not_retried(
    cli_env: CliEnv, db: psycopg.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    calls: list[list[str]] = []

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        calls.append(argv)
        if '--ignore-missing-args' in argv:
            return subprocess.CompletedProcess(argv, 30, '', 'rsync error: timeout in data send/receive\n')
        return subprocess.CompletedProcess(argv, 0, 'Number of files: 2 (reg: 1, dir: 1)\n', '')

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    assert cli.main(['pull', 'hostB']) == 1
    assert len(calls) == 4
    atuin = beat(cli_env, 'hostB')['sources']['atuin']
    assert atuin['status'] == 'error'
    assert atuin['error'].startswith('rsync exit 30')
    assert attempts(db)[0][1] == 'failed'
    assert not atuin_dir(cli_env, 'hostB').exists()


def test_local_sqlite_error_is_an_error_without_retry(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = home / '.atuin' / 'data' / 'history.db'
    source.parent.mkdir(parents=True)
    garbage(source)
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 1
    atuin = beat(cli_env, 'hostA')['sources']['atuin']
    assert atuin['status'] == 'error'
    assert 'not a database' in atuin['error']
    assert not (atuin_dir(cli_env) / 'history.db').exists()
    assert attempts(db)[0][1] == 'failed'
    assert capsys.readouterr().err.startswith('hostA: failed: ')


def test_staging_is_outside_the_host_inbox_dir(cli_env: CliEnv, tmp_path: Path, home: Path) -> None:
    make_atuin_plain(home / '.atuin' / 'data' / 'history.db', rows=3)
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 0
    assert [p.name for p in atuin_dir(cli_env).iterdir()] == ['history.db']
    default = cli_env.inbox.parent / 'pull-staging' / 'hostA'
    assert default.is_dir()
    assert not any(p.name.startswith('pull-staging') for p in cli_env.inbox.rglob('*'))
    elsewhere = tmp_path / 'elsewhere'
    assert cli.main(['pull', 'hostA', '--force', '--staging', str(elsewhere)]) == 0
    assert (elsewhere / 'hostA').is_dir()
    assert [p.name for p in atuin_dir(cli_env).iterdir()] == ['history.db']


def test_ssh_staging_flag_moves_the_raw_copy(cli_env: CliEnv, tmp_path: Path, fakessh: Path) -> None:
    make_home(tmp_path)
    make_atuin_plain(tmp_path / 'home' / '.atuin' / 'data' / 'history.db', rows=3)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    elsewhere = tmp_path / 'elsewhere'
    assert cli.main(['pull', 'hostB', '--staging', str(elsewhere)]) == 0
    assert (elsewhere / 'hostB' / 'atuin-raw' / 'history.db').exists()
    assert not (cli_env.inbox.parent / 'pull-staging').exists()
    assert [p.name for p in atuin_dir(cli_env, 'hostB').iterdir()] == ['history.db']


def test_dry_run_prints_the_atuin_lines(
    cli_env: CliEnv, home: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local', 'hostB': 'ssh://ryan@hostb:2222'})
    assert cli.main(['pull', '--all', '--dry-run']) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 8
    assert lines[3] == f'snapshot {home}/.atuin/data/history.db'
    ssh_line = lines[7]
    assert '--stats' not in ssh_line
    assert '--ignore-missing-args' in ssh_line
    assert 'ryan@hostb:.atuin/data/history.db' in ssh_line
    assert 'ryan@hostb:.atuin/data/history.db-wal' in ssh_line
    assert not (tmp_path / 'pull-staging').exists()
    assert not cli_env.inbox.parent.joinpath('pull-staging').exists()


def test_stale_staged_copy_does_not_count_as_a_pull(cli_env: CliEnv, tmp_path: Path, fakessh: Path) -> None:
    home_dir = make_home(tmp_path)
    (home_dir / '.atuin' / 'data').mkdir(parents=True)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    stale = cli_env.inbox.parent / 'pull-staging' / 'hostB' / 'atuin-raw'
    make_atuin_plain(stale / 'history.db', rows=3)
    assert cli.main(['pull', 'hostB']) == 0
    assert beat(cli_env, 'hostB')['sources']['atuin'] == {'status': 'absent'}
    assert not atuin_dir(cli_env, 'hostB').exists()


@needs_user
def test_unreadable_atuin_dir_is_an_error_and_all_continues(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = home / '.atuin' / 'data'
    data.mkdir(parents=True)
    data.chmod(0)
    write_config(cli_env, {'hostA': 'local', 'hostZ': 'local'})
    try:
        assert cli.main(['pull', '--all']) == 1
    finally:
        data.chmod(0o755)
    err = capsys.readouterr().err
    assert err.count('failed: ') == 2
    assert 'Permission denied' in err
    assert beat(cli_env, 'hostA')['sources']['atuin']['status'] == 'error'
    assert beat(cli_env, 'hostZ')['sources']['atuin']['status'] == 'error'
    assert [r[:2] for r in attempts(db)] == [('hostA', 'failed'), ('hostZ', 'failed')]
    assert all(r[3] is not None for r in attempts(db))


@pytest.mark.parametrize('where', ['local', 'ssh'])
def test_inbox_copy_is_a_rollback_journal_file(
    where: str, cli_env: CliEnv, tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = 'hostA'
    if where == 'ssh':
        monkeypatch.setenv('PATH', f'{tmp_path / "bin"}:{os.environ["PATH"]}')
        (tmp_path / 'bin').mkdir()
        shutil.copy(FAKESSH, tmp_path / 'bin' / 'ssh')
        monkeypatch.setenv('FAKESSH_LOG', str(tmp_path / 'ssh.log'))
        monkeypatch.setenv('FAKESSH_HOME', str(home))
        monkeypatch.setenv('HOME', str(tmp_path / 'nohome'))
    make_atuin_plain(home / '.atuin' / 'data' / 'history.db', rows=3)
    write_config(cli_env, {host: 'local' if where == 'local' else 'ssh://hostb'})
    assert cli.main(['pull', host]) == 0
    header = (atuin_dir(cli_env, host) / 'history.db').read_bytes()[:20]
    assert (header[18], header[19]) == (1, 1)
    # a later plain read-only open leaves nothing beside the file
    conn = sqlite3.connect(f'{(atuin_dir(cli_env, host) / "history.db").as_uri()}?mode=ro', uri=True)
    conn.execute('select count(*) from history').fetchone()
    conn.close()
    assert [p.name for p in atuin_dir(cli_env, host).iterdir()] == ['history.db']


def test_atuin_rsync_exit_255_is_an_error_not_unreachable(
    cli_env: CliEnv, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostB': 'ssh://hostb'})

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        if '--ignore-missing-args' in argv:
            return subprocess.CompletedProcess(argv, 255, '', 'ssh: connect to host hostb port 22: Connection reset\n')
        return subprocess.CompletedProcess(argv, 0, 'Number of files: 2 (reg: 1, dir: 1)\n', '')

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    assert cli.main(['pull', 'hostB']) == 1
    sources = beat(cli_env, 'hostB')['sources']
    assert sources['claude'] == {'status': 'ok', 'files': 1}
    assert sources['atuin']['status'] == 'error'
    assert sources['atuin']['error'].startswith('rsync exit 255: ssh: connect to host')
    rows = attempts(db)
    assert [r[1] for r in rows] == ['failed']
    assert capsys.readouterr().err.startswith('hostB: failed: ')


@pytest.mark.parametrize('inside', ['', 'sub/dir'])
def test_staging_inside_the_inbox_is_rejected(
    inside: str, cli_env: CliEnv, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    target = cli_env.inbox / inside
    assert cli.main(['pull', 'hostA', '--staging', str(target)]) == 2
    assert 'must not be the inbox or inside it' in capsys.readouterr().err
    assert not (cli_env.inbox / 'hostA').exists()
    assert not (cli_env.inbox / 'sub').exists()
    # a symlink into the inbox is the same place
    link = cli_env.root / 'link'
    link.symlink_to(cli_env.inbox)
    assert cli.main(['pull', 'hostA', '--staging', str(link), '--dry-run']) == 2


def test_ingest_counts_the_pulled_rows(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    writer = make_atuin_wal(home / '.atuin' / 'data' / 'history.db', rows=4)
    write_config(cli_env, {'hostA': 'local'})
    try:
        assert cli.main(['pull', 'hostA']) == 0
    finally:
        writer.close()
    capsys.readouterr()
    assert cli.main(['ingest']) == 0
    assert db.execute('select count(*) from shell_commands').fetchone() == (5,)
