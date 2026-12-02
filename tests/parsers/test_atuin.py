import importlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import psycopg
from tests.conftest import CliEnv
from tests.test_land import count, ingest

from brain_dongle.records import ParseContext, ShellCommand

FIXTURE = Path(__file__).parent.parent / 'fixtures' / 'atuin' / 'make_fixture.py'
PARSER = 'brain_dongle.parsers.atuin'
CTX = ParseContext(host='hostA', source='atuin', rel_path='history.db', file_version_id=1)


def make(path: Path, *flags: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([sys.executable, str(FIXTURE), str(path), *flags], check=True)
    return path


def parse(path: Path) -> dict[str, ShellCommand]:
    out: dict[str, ShellCommand] = {}
    for rec in importlib.import_module(PARSER).parse(path, CTX):
        assert isinstance(rec, ShellCommand)
        out[rec.source_command_id] = rec
    return out


def test_accepts_history_db_only() -> None:
    assert importlib.import_module(PARSER).accepts('history.db')
    assert not importlib.import_module(PARSER).accepts('records.db')
    assert not importlib.import_module(PARSER).accepts('meta.db')
    assert not importlib.import_module(PARSER).accepts('key')


def test_row_count_and_fields(tmp_path: Path) -> None:
    recs = parse(make(tmp_path / 'history.db'))
    assert len(recs) == 5
    c1 = recs['c1']
    assert c1.ts == datetime(2025, 12, 2, 0, 0, 0, 123456, tzinfo=UTC)  # exact µs, ns remainder dropped
    assert c1.duration_ms == 1  # 1_500_000 ns
    assert c1.exit_code == 0
    assert (c1.command, c1.cwd, c1.shell_session, c1.hostname) == ('ls -la', '/tmp/a', 'sess1', 'boxA:alice')
    assert c1.deleted_at is None


def test_negative_duration_and_exit_are_null(tmp_path: Path) -> None:
    recs = parse(make(tmp_path / 'history.db'))
    assert recs['c2'].duration_ms is None
    assert recs['c2'].exit_code == 0
    assert recs['c3'].exit_code is None
    assert recs['c3'].duration_ms == 2000


def test_deleted_at_carried(tmp_path: Path) -> None:
    recs = parse(make(tmp_path / 'history.db'))
    assert recs['c4'].deleted_at == datetime(2025, 12, 2, 1, 0, 0, 123, tzinfo=UTC)
    assert [k for k, v in recs.items() if v.deleted_at] == ['c4']


def test_parses_from_read_only_directory(tmp_path: Path) -> None:
    d = tmp_path / 'ro'
    path = make(d / 'history.db')
    assert not list(d.glob('history.db-*'))
    path.chmod(0o444)
    d.chmod(0o555)
    try:
        assert len(parse(path)) == 5
        assert not list(d.glob('history.db-*'))
    finally:
        d.chmod(0o755)
        path.chmod(0o644)


def test_ingest_then_newer_snapshot_keeps_missing_row(db: psycopg.Connection, cli_env: CliEnv) -> None:
    path = cli_env.inbox / 'hostA' / 'atuin' / 'history.db'
    make(path)
    assert ingest(cli_env) == 0
    assert db.execute('select count(*), count(deleted_at) from shell_commands').fetchone() == (5, 1)
    assert db.execute('select distinct host from shell_commands').fetchall() == [('hostA',)]
    path.unlink()
    make(path, '--newer')
    assert ingest(cli_env) == 0
    assert count(db, 'shell_commands') == 6
    deleted = db.execute(
        'select source_command_id from shell_commands where deleted_at is not null order by source_command_id'
    ).fetchall()
    assert deleted == [('c4',), ('c5',)]
    assert db.execute("select count(*) from shell_commands where source_command_id = 'c2'").fetchone() == (1,)
