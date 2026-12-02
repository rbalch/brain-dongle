import hashlib
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from brain_dongle import __version__
from brain_dongle.cli import main

SOURCES = ('claude', 'codex', 'pi')
needs_nonroot = pytest.mark.skipif(os.geteuid() == 0, reason='permission tests need a non-root user')


def make_atuin(path: Path, wal: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    if wal:
        conn.execute('pragma journal_mode=wal')
        conn.execute('pragma wal_autocheckpoint=0')
    conn.execute('create table history(id text)')
    conn.execute("insert into history values('a')")
    conn.commit()
    return conn


@pytest.fixture
def world(tmp_path: Path) -> dict[str, Path]:
    tools = tmp_path / 'tools'
    for name, rel in (('claude', 'proj/s1.jsonl'), ('codex', '2026/12/r.jsonl'), ('pi', 'a/p.jsonl')):
        f = tools / name / rel
        f.parent.mkdir(parents=True)
        f.write_text('{"x": 1}\n')
    atuin = tools / 'atuin' / 'history.db'
    atuin.parent.mkdir()
    make_atuin(atuin).close()
    (tools / 'atuin' / 'key').write_text('not-shipped')
    return {
        'tools': tools,
        'dest': tmp_path / 'dest',
        'state': tmp_path / 'state',
        **{n: tools / n for n in SOURCES},
        'atuin': atuin,
    }


def ship(w: dict[str, Path], *extra: str, host: str | None = 'hostA', overrides: dict[str, Path] | None = None) -> int:
    paths = {n: w[n] for n in (*SOURCES, 'atuin')} | (overrides or {})
    argv = ['ship', '--dest', str(w['dest']), '--state-dir', str(w['state'])]
    if host:
        argv += ['--host', host]
    for name, p in paths.items():
        argv += ['--source', f'{name}={p}']
    return main([*argv, *extra])


def tree(root: Path) -> dict[str, str]:
    if not root.exists():
        return {}
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob('*'))
        if p.is_file()
    }


def heartbeat(w: dict[str, Path], host: str = 'hostA') -> dict:
    return json.loads((w['dest'] / host / '_ship.json').read_text())


def test_tree_lands_with_heartbeat(world: dict[str, Path]) -> None:
    assert ship(world) == 0
    base = world['dest'] / 'hostA'
    assert (base / 'claude/proj/s1.jsonl').read_text() == '{"x": 1}\n'
    assert (base / 'codex/2026/12/r.jsonl').exists()
    assert (base / 'pi/a/p.jsonl').exists()
    with sqlite3.connect(base / 'atuin/history.db') as conn:
        assert conn.execute('select id from history').fetchall() == [('a',)]
    assert sorted(tree(world['dest'])) == sorted(
        [
            'hostA/_ship.json',
            'hostA/atuin/history.db',
            'hostA/claude/proj/s1.jsonl',
            'hostA/codex/2026/12/r.jsonl',
            'hostA/pi/a/p.jsonl',
        ]
    )
    hb = heartbeat(world)
    assert set(hb) == {'host', 'shipped_at', 'shipper_version', 'sources'}
    assert hb['host'] == 'hostA'
    assert hb['shipper_version'] == __version__
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ', hb['shipped_at'])
    assert hb['sources'] == {
        'claude': {'status': 'ok', 'files': 1},
        'codex': {'status': 'ok', 'files': 1},
        'pi': {'status': 'ok', 'files': 1},
        'atuin': {'status': 'ok', 'files': 1},
    }


def test_rerun_keeps_paths_and_hashes(world: dict[str, Path]) -> None:
    assert ship(world) == 0
    first = tree(world['dest'])
    assert ship(world) == 0
    second = tree(world['dest'])
    first.pop('hostA/_ship.json')
    second.pop('hostA/_ship.json')
    assert first == second


def test_dry_run_writes_nothing(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert ship(world, '--dry-run') == 0
    assert not world['dest'].exists() or not list(world['dest'].rglob('*'))
    assert not world['state'].exists() or not list(world['state'].rglob('*'))
    out = capsys.readouterr().out
    assert 'rsync' in out
    assert 'shipper_version' in out


def test_dry_run_marks_absent(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    assert ship(world, '--dry-run', overrides={'pi': world['tools'] / 'nope'}) == 0
    assert '"absent"' in capsys.readouterr().out


def test_deleted_source_file_keeps_dest_copy(world: dict[str, Path]) -> None:
    assert ship(world) == 0
    (world['claude'] / 'proj/s1.jsonl').unlink()
    assert ship(world) == 0
    assert (world['dest'] / 'hostA/claude/proj/s1.jsonl').exists()


def test_missing_source_is_absent(world: dict[str, Path]) -> None:
    assert ship(world, overrides={'codex': world['tools'] / 'nope'}) == 0
    assert heartbeat(world)['sources']['codex'] == {'status': 'absent'}
    assert not (world['dest'] / 'hostA/codex').exists()


def test_all_absent_still_writes_heartbeat(world: dict[str, Path]) -> None:
    gone = world['tools'] / 'gone'
    over = {n: gone / n for n in (*SOURCES, 'atuin')}
    assert ship(world, overrides=over) == 0
    assert {v['status'] for v in heartbeat(world)['sources'].values()} == {'absent'}


@needs_nonroot
def test_unreadable_source_is_error_others_ship(world: dict[str, Path]) -> None:
    locked = world['codex'] / '2026'
    locked.chmod(0)
    try:
        assert ship(world) == 1
    finally:
        locked.chmod(0o755)
    src = heartbeat(world)['sources']
    assert src['codex']['status'] == 'error'
    assert 'rsync exit' in src['codex']['error']
    assert src['claude']['status'] == 'ok'
    assert src['atuin']['status'] == 'ok'
    assert (world['dest'] / 'hostA/claude/proj/s1.jsonl').exists()


def test_atuin_directory_is_error(world: dict[str, Path]) -> None:
    assert ship(world, overrides={'atuin': world['tools'] / 'atuin'}) == 1
    assert heartbeat(world)['sources']['atuin']['status'] == 'error'
    assert not (world['dest'] / 'hostA/atuin').exists()


def test_unknown_source_name_is_argparse_error(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        main(['ship', '--dest', str(world['dest']), '--source', f'bogus={world["tools"]}'])
    assert exc.value.code == 2
    assert "unknown source 'bogus'" in capsys.readouterr().err


@pytest.mark.parametrize('host', ['', '-x', '.hidden', 'a/b', '../up'])
def test_bad_host_is_argparse_error(world: dict[str, Path], host: str) -> None:
    with pytest.raises(SystemExit) as exc:
        main(['ship', '--dest', str(world['dest']), '--host', host])
    assert exc.value.code == 2
    assert not world['dest'].exists()


@needs_nonroot
def test_heartbeat_failure_is_exit_1(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    gone = world['tools'] / 'gone'
    host_dir = world['dest'] / 'hostA'
    host_dir.mkdir(parents=True)
    host_dir.chmod(0o555)
    try:
        code = ship(world, overrides={n: gone / n for n in (*SOURCES, 'atuin')})
    finally:
        host_dir.chmod(0o755)
    assert code == 1
    assert not (host_dir / '_ship.json').exists()
    err = capsys.readouterr().err
    assert 'heartbeat not shipped' in err
    assert 'rsync exit' in err


def test_symlinks_are_not_counted(world: dict[str, Path]) -> None:
    (world['claude'] / 'proj/link.jsonl').symlink_to(world['claude'] / 'proj/s1.jsonl')
    (world['claude'] / 'dirlink').symlink_to(world['codex'])
    assert ship(world) == 0
    assert heartbeat(world)['sources']['claude'] == {'status': 'ok', 'files': 1}


def test_rsync_error_carries_reason(world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    if os.geteuid() == 0:
        pytest.skip('permission tests need a non-root user')
    locked = world['codex'] / '2026'
    locked.chmod(0)
    try:
        assert ship(world) == 1
    finally:
        locked.chmod(0o755)
    error = heartbeat(world)['sources']['codex']['error']
    assert error.startswith('rsync exit 23: ')
    assert 'Permission denied' in error
    assert not error.split(': ', 1)[1].startswith('rsync error:')
    assert f'codex: error {error}' in capsys.readouterr().err


WRITER = """
import os, sqlite3, sys
c = sqlite3.connect(sys.argv[1])
c.execute('pragma journal_mode=wal')
c.execute('pragma wal_autocheckpoint=0')
c.execute('create table history(id text)')
for i in range(5):
    c.execute('insert into history values (?)', (f'row{i}',))
    c.commit()
os._exit(0)
"""


def file_state(path: Path) -> tuple[int, str]:
    return path.stat().st_mtime_ns, hashlib.sha256(path.read_bytes()).hexdigest()


def test_live_wal_source_is_never_written(world: dict[str, Path], tmp_path: Path) -> None:
    live = tmp_path / 'live'
    live.mkdir()
    db = live / 'history.db'
    subprocess.run([sys.executable, '-c', WRITER, str(db)], check=True)
    wal, shm = live / 'history.db-wal', live / 'history.db-shm'
    assert wal.stat().st_size > 0
    assert shm.exists()
    before = {p.name: file_state(p) for p in (db, wal)}
    assert ship(world, overrides={'atuin': db}) == 0
    assert {p.name: file_state(p) for p in (db, wal)} == before
    assert wal.exists()
    assert shm.exists()
    with sqlite3.connect(world['dest'] / 'hostA/atuin/history.db') as conn:
        assert len(conn.execute('select id from history').fetchall()) == 5


def test_uri_special_characters_in_path(world: dict[str, Path], tmp_path: Path) -> None:
    odd = tmp_path / 'we?ird#x%41'
    odd.mkdir()
    db = odd / 'history.db'
    make_atuin(db).close()
    assert ship(world, overrides={'atuin': db}) == 0
    with sqlite3.connect(world['dest'] / 'hostA/atuin/history.db') as conn:
        assert conn.execute('select id from history').fetchall() == [('a',)]
    assert sorted(p.name for p in odd.iterdir()) == ['history.db']
    assert sorted(p.name for p in tmp_path.iterdir() if p.name.startswith('we')) == ['we?ird#x%41']


def test_snapshot_colliding_with_source_is_error(world: dict[str, Path]) -> None:
    state = world['state']
    colliding = state / 'atuin' / 'history.db'
    colliding.parent.mkdir(parents=True)
    make_atuin(colliding).close()
    before = file_state(colliding)
    assert ship(world, overrides={'atuin': colliding}) == 1
    assert file_state(colliding) == before
    assert heartbeat(world)['sources']['atuin']['status'] == 'error'


def test_wal_uncheckpointed_row_is_shipped(world: dict[str, Path], tmp_path: Path) -> None:
    wal_db = tmp_path / 'wal' / 'history.db'
    wal_db.parent.mkdir()
    writer = make_atuin(wal_db, wal=True)
    writer.execute("insert into history values('only-in-wal')")
    writer.commit()
    try:
        assert wal_db.with_name('history.db-wal').stat().st_size > 0
        assert ship(world, overrides={'atuin': wal_db}) == 0
    finally:
        writer.close()
    with sqlite3.connect(world['dest'] / 'hostA/atuin/history.db') as conn:
        assert ('only-in-wal',) in conn.execute('select id from history').fetchall()


@needs_nonroot
def test_readonly_open_failure_is_error_and_writes_nothing(world: dict[str, Path], tmp_path: Path) -> None:
    ro_dir = tmp_path / 'rodir'
    ro_dir.mkdir()
    db = ro_dir / 'history.db'
    make_atuin(db, wal=True).close()
    assert sorted(p.name for p in ro_dir.iterdir()) == ['history.db']
    before = tree(ro_dir)
    ro_dir.chmod(0o555)
    try:
        assert ship(world, overrides={'atuin': db}) == 1
        assert sorted(p.name for p in ro_dir.iterdir()) == ['history.db']
        assert tree(ro_dir) == before
    finally:
        ro_dir.chmod(0o755)
    assert heartbeat(world)['sources']['atuin']['status'] == 'error'
    assert not (world['dest'] / 'hostA/atuin/history.db').exists()


def test_source_files_unchanged(world: dict[str, Path]) -> None:
    def snap() -> dict[str, tuple[int, str]]:
        return {
            str(p): (p.stat().st_mtime_ns, hashlib.sha256(p.read_bytes()).hexdigest())
            for p in sorted(world['tools'].rglob('*'))
            if p.is_file()
        }

    before = snap()
    assert ship(world) == 0
    assert snap() == before
    assert not (world['dest'] / 'hostA/atuin/key').exists()


def test_default_host_is_short_hostname(world: dict[str, Path]) -> None:
    assert ship(world, host=None) == 0
    short = socket.gethostname().split('.')[0]
    assert (world['dest'] / short / '_ship.json').exists()
    assert heartbeat(world, short)['host'] == short
