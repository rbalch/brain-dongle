import hashlib
import json
import os
import sys
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest

from brain_dongle import cli
from tests.conftest import CliEnv

SHIP = {'host': 'hostA', 'shipped_at': '2026-12-03T01:00:00Z', 'shipper_version': '0.1.0', 'sources': {}}


def write(env: CliEnv, rel: str, content: str) -> Path:
    path = env.inbox / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    return path


def ingest(env: CliEnv, *extra: str) -> int:
    return cli.main(['ingest', '--inbox', str(env.inbox), '--archive', str(env.archive), *extra])


def count(db: psycopg.Connection, table: LiteralString) -> int:
    row = db.execute(f'select count(*) from {table}').fetchone()
    assert row is not None
    return row[0]


def synthetic_inbox(env: CliEnv) -> None:
    write(env, 'hostA/noparser/p/s1.jsonl', '{"x":1}\n')
    write(env, 'hostA/noparser/p/s2.jsonl', '{"x":2}\n')
    write(env, 'hostB/noparser/2026/r1.jsonl', '{"x":3}\n')
    write(env, 'hostA/_ship.json', json.dumps(SHIP))


def test_land_twice_is_idempotent(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    synthetic_inbox(cli_env)
    assert ingest(cli_env) == 0
    first = capsys.readouterr().out
    assert first.startswith('ingest run ')
    assert first.strip().endswith('ok: landed 3 files, parsed 0, 0 parse errors')
    before = (count(db, 'raw_files'), count(db, 'file_versions'), count(db, 'ships'))
    assert before == (3, 3, 1)
    assert ingest(cli_env) == 0
    assert capsys.readouterr().out.strip().endswith('ok: landed 0 files, parsed 0, 0 parse errors')
    assert (count(db, 'raw_files'), count(db, 'file_versions'), count(db, 'ships')) == before
    files = [p for p in cli_env.archive.rglob('*') if p.is_file()]
    assert len(files) == 3
    for path in files:
        assert hashlib.sha256(path.read_bytes()).hexdigest() == path.name
        assert path.parent.name == path.name[:2]
    for sha, archive_path in db.execute('select sha256, archive_path from raw_files').fetchall():
        assert archive_path == f'{sha[:2]}/{sha}'


def test_same_bytes_two_hosts(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/claude/s.jsonl', 'same\n')
    write(cli_env, 'hostB/claude/s.jsonl', 'same\n')
    assert ingest(cli_env) == 0
    assert count(db, 'raw_files') == 1
    assert count(db, 'file_versions') == 2


def test_changed_bytes_new_version_only_newest_parsed(
    db: psycopg.Connection, cli_env: CliEnv, fake_parser: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests import fakeparser

    path = write(cli_env, 'hostA/nomod/s.json', '[]')
    assert ingest(cli_env) == 0  # no parser for nomod yet: stays unparsed
    monkeypatch.setitem(sys.modules, 'brain_dongle.parsers.nomod', fakeparser)
    path.write_text('[{"kind":"session","id":"new"}]')
    assert ingest(cli_env) == 0
    rows = db.execute('select id, parsed_at is not null from file_versions order by id').fetchall()
    assert [parsed for _, parsed in rows] == [False, True]
    assert fakeparser.CALLS == [('s.json', '[{"kind":"session","id":"new"}]')]


def test_malformed_ship_is_a_parse_error_not_a_crash(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    write(cli_env, 'hostA/_ship.json', '{not json')
    write(cli_env, 'hostA/noparser/s.jsonl', 'x\n')
    assert ingest(cli_env) == 0
    assert 'ok: landed 1 files, parsed 0, 1 parse errors' in capsys.readouterr().out
    row = db.execute('select status, parse_errors, error from ingest_runs').fetchone()
    assert row is not None
    assert row[:2] == ('ok', 1)
    assert 'hostA' in row[2]
    assert count(db, 'ships') == 0


def test_landing_exception_fails_the_run(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/claude/s.jsonl', 'x\n')
    cli_env.archive.write_text('i am a file, not a directory')
    assert ingest(cli_env) == 1
    row = db.execute('select status, error, finished_at from ingest_runs').fetchone()
    assert row is not None
    assert row[0] == 'failed'
    assert row[1]
    assert row[2] is not None


def test_bad_source_directory_names_are_skipped(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/a.b/s.jsonl', 'x\n')
    write(cli_env, 'hostA/X/s.jsonl', 'y\n')
    write(cli_env, 'hostA/claude/s.jsonl', 'z\n')
    assert ingest(cli_env) == 0
    assert db.execute('select source from file_versions').fetchall() == [('claude',)]


def run_row(db: psycopg.Connection) -> tuple[str, int, str | None]:
    row = db.execute('select status, parse_errors, error from ingest_runs order by id desc limit 1').fetchone()
    assert row is not None
    return row


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads mode-000 directories')
def test_unreadable_directory_fails_the_run_but_lands_the_rest(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    write(cli_env, 'hostA/claude/ok.jsonl', 'a\n')
    locked = write(cli_env, 'hostA/claude/locked/x.jsonl', 'b\n').parent
    write(cli_env, 'hostB/claude/s.jsonl', 'c\n')
    locked.chmod(0)
    try:
        assert ingest(cli_env) == 1
    finally:
        locked.chmod(0o700)
    status, _, error = run_row(db)
    assert status == 'failed'
    assert error is not None
    assert 'locked' in error
    landed = db.execute('select host, rel_path from file_versions order by 1, 2').fetchall()
    assert landed == [('hostA', 'ok.jsonl'), ('hostB', 's.jsonl')]
    assert 'failed' in capsys.readouterr().err


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads mode-000 files')
def test_unreadable_file_fails_the_run_but_lands_the_rest(db: psycopg.Connection, cli_env: CliEnv) -> None:
    locked = write(cli_env, 'hostA/claude/locked.jsonl', 'b\n')
    write(cli_env, 'hostB/claude/s.jsonl', 'c\n')
    locked.chmod(0)
    try:
        assert ingest(cli_env) == 1
    finally:
        locked.chmod(0o600)
    status, _, error = run_row(db)
    assert status == 'failed'
    assert error is not None
    assert 'locked.jsonl' in error
    assert db.execute('select host from file_versions').fetchall() == [('hostB',)]


def test_non_utf8_filename_fails_the_run_but_lands_the_rest(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/claude/ok.jsonl', 'a\n')
    write(cli_env, 'hostB/claude/s.jsonl', 'c\n')
    with open(os.fsencode(cli_env.inbox / 'hostA/claude') + b'/bad\xff.jsonl', 'wb') as f:
        f.write(b'x')
    assert ingest(cli_env) == 1
    status, _, error = run_row(db)
    assert status == 'failed'
    assert error is not None
    assert 'UnicodeEncodeError' in error
    assert db.execute('select host, rel_path from file_versions order by 1, 2').fetchall() == [
        ('hostA', 'ok.jsonl'),
        ('hostB', 's.jsonl'),
    ]


@pytest.mark.parametrize(
    'body',
    [
        '{"shipped_at":"2026-12-03T01:00:00Z","sources":{"a":NaN}}',
        '{"shipped_at":"2026-12-03T01:00:00Z","sources":{"a":"x\\u0000y"}}',
        '{"shipped_at":"2026-12-03T01:00:00Z","shipper_version":"1\\u00002","sources":{}}',
        '{"shipped_at":"2026-12-03\\u0000","sources":{}}',
    ],
)
def test_heartbeat_the_database_rejects_is_malformed_not_a_crash(
    db: psycopg.Connection, cli_env: CliEnv, body: str
) -> None:
    write(cli_env, 'hostA/_ship.json', body)
    write(cli_env, 'zhost/claude/s.jsonl', 'z\n')
    assert ingest(cli_env) == 0
    status, errors, error = run_row(db)
    assert (status, errors) == ('ok', 1)
    assert error is not None
    assert 'hostA' in error
    assert count(db, 'ships') == 0
    assert db.execute('select host from file_versions').fetchall() == [('zhost',)]


def test_ship_host_comes_from_the_directory(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/_ship.json', json.dumps({**SHIP, 'host': 'evil'}))
    assert ingest(cli_env) == 0
    assert db.execute('select host from ships').fetchall() == [('hostA',)]


def test_existing_archive_file_is_never_overwritten(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/claude/s.jsonl', 'real bytes\n')
    sha = hashlib.sha256(b'real bytes\n').hexdigest()
    seeded = cli_env.archive / sha[:2] / sha
    seeded.parent.mkdir(parents=True)
    seeded.write_text('different bytes')
    os.utime(seeded, (1_000_000_000, 1_000_000_000))
    before = seeded.stat()
    assert ingest(cli_env) == 0
    after = seeded.stat()
    assert seeded.read_text() == 'different bytes'
    assert (after.st_mtime, after.st_ino) == (before.st_mtime, before.st_ino)
    assert count(db, 'file_versions') == 1


def test_unchanged_files_get_no_temp_copy(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import land

    write(cli_env, 'hostA/claude/s.jsonl', 'x\n')
    assert ingest(cli_env) == 0
    copies: list[Path] = []
    real = land._copy_hashing

    def spy(src: Path, tmp_dir: Path) -> tuple[Path, str, int]:
        copies.append(src)
        return real(src, tmp_dir)

    monkeypatch.setattr(land, '_copy_hashing', spy)
    assert ingest(cli_env) == 0
    assert copies == []


def test_temp_files_live_in_dot_tmp_and_stale_ones_are_removed(db: psycopg.Connection, cli_env: CliEnv) -> None:
    stale = cli_env.archive / '.tmp' / 'land-stale'
    stale.parent.mkdir(parents=True)
    stale.write_text('left by a killed run')
    write(cli_env, 'hostA/claude/s.jsonl', 'x\n')
    assert ingest(cli_env) == 0
    assert list((cli_env.archive / '.tmp').iterdir()) == []
    assert count(db, 'raw_files') == 1


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads mode-000 paths')
@pytest.mark.parametrize('what', ['host_dir', 'ship_file'])
def test_unreadable_host_dir_or_heartbeat_does_not_stop_later_hosts(
    db: psycopg.Connection, cli_env: CliEnv, fake_parser: object, what: str
) -> None:
    write(cli_env, 'aaa/_ship.json', json.dumps({**SHIP, 'host': 'aaa'}))
    write(cli_env, 'aaa/fake/a.json', '[]')
    write(cli_env, 'hostB/fake/b.json', '[{"kind":"session","id":"b"}]')
    locked = cli_env.inbox / 'aaa' if what == 'host_dir' else cli_env.inbox / 'aaa' / '_ship.json'
    locked.chmod(0)
    try:
        assert ingest(cli_env) == 1
    finally:
        locked.chmod(0o700)
    status, _, error = run_row(db)
    assert status == 'failed'
    assert error is not None
    assert 'aaa' in error
    assert db.execute("select parsed_at is not null from file_versions where host = 'hostB'").fetchone() == (True,)
    assert db.execute('select count(*) from sessions').fetchone() == (1,)
    landed = db.execute('select files_landed from ingest_runs').fetchone()
    assert landed is not None
    assert landed[0] == count(db, 'file_versions')


def test_second_concurrent_ingest_is_refused(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle.commands.ingest import LOCK_KEY_SQL, LOCK_NAME

    write(cli_env, 'hostA/claude/s.jsonl', 'x\n')
    with psycopg.connect(cli_env.url, autocommit=True) as holder:
        holder.execute('select pg_advisory_lock(' + LOCK_KEY_SQL + ')', (LOCK_NAME,))
        assert ingest(cli_env) == 1
    assert 'another ingest is running' in capsys.readouterr().err
    assert count(db, 'ingest_runs') == 0
    assert count(db, 'file_versions') == 0
    assert ingest(cli_env) == 0  # the lock is gone once the holder disconnects


def test_nul_in_a_collected_error_does_not_crash_the_run(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import land

    real = land.land

    def land_with_nul(
        conn: psycopg.Connection, inbox: Path, archive: Path, result: land.LandResult | None = None
    ) -> land.LandResult:
        result = real(conn, inbox, archive, result)
        result.errors.append('hostA/_ship.json: echoes \x00 from the file')
        return result

    monkeypatch.setattr(land, 'land', land_with_nul)
    write(cli_env, 'hostA/claude/s.jsonl', 'x\n')
    assert ingest(cli_env) == 0
    status, errors, error = run_row(db)
    assert (status, errors) == ('ok', 1)
    assert error == 'hostA/_ship.json: echoes � from the file'


@pytest.mark.skipif(os.geteuid() == 0, reason='root reads mode-000 directories')
def test_failed_run_counts_files_landed_before_the_error(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/claude/a.jsonl', 'a\n')
    write(cli_env, 'hostA/claude/b.jsonl', 'b\n')
    locked = write(cli_env, 'hostA/claude/zlocked/x.jsonl', 'c\n').parent
    locked.chmod(0)
    try:
        assert ingest(cli_env) == 1
    finally:
        locked.chmod(0o700)
    assert run_row(db)[0] == 'failed'
    row = db.execute('select files_landed from ingest_runs').fetchone()
    assert row == (2,)
    assert count(db, 'file_versions') == 2


def test_run_that_raises_after_landing_keeps_files_landed(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import parse

    def boom(*args: object, **kwargs: object) -> parse.ParseResult:
        raise RuntimeError('parse loop exploded')

    monkeypatch.setattr(parse, 'parse_pending', boom)
    write(cli_env, 'hostA/claude/a.jsonl', 'a\n')
    write(cli_env, 'hostA/claude/b.jsonl', 'b\n')
    assert ingest(cli_env) == 1
    assert run_row(db)[0] == 'failed'
    assert db.execute('select files_landed from ingest_runs').fetchone() == (2,)
    assert count(db, 'file_versions') == 2
