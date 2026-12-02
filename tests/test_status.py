import json
from datetime import UTC, datetime

import psycopg
import pytest

from brain_dongle import cli
from tests.conftest import CliEnv
from tests.test_land import ingest, write

SHIP = {'host': 'hostA', 'shipped_at': '2026-12-03T01:00:00Z', 'shipper_version': '0.1.0', 'sources': {}}


def status(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert cli.main(['status']) == 0
    return capsys.readouterr().out


def run(db: psycopg.Connection, day: str, state: str = 'ok', errors: int = 0) -> None:
    db.execute(
        'insert into ingest_runs (started_at, status, parse_errors) values (%s, %s, %s)',
        (datetime.fromisoformat(f'{day}T03:00:00+00:00'), state, errors),
    )


def alert(db: psycopg.Connection, day: str) -> None:
    db.execute(
        "insert into alerts (sent_at, kind, message, delivered) values (%s, 'x', 'm', true)",
        (datetime.fromisoformat(f'{day}T12:00:00+00:00'),),
    )


def test_status_rows_and_footer(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    cli_env.config.write_text('[hosts.laptop]\nmax_silent_nights = 3\n')
    write(cli_env, 'hostA/claude/p/s1.jsonl', '{"x":1}\n')
    write(cli_env, 'hostA/claude/p/s2.jsonl', '{"x":2}\n')
    write(cli_env, 'hostA/atuin/records.db', 'db')
    write(cli_env, 'hostA/_ship.json', json.dumps(SHIP))
    assert ingest(cli_env) == 0
    out = status(capsys).splitlines()
    assert out[0] == 'hostA  last ship 2026-12-03 01:00'
    assert out[1] == '  atuin: files 1, commands 0'
    assert out[2] == '  claude: files 2, sessions 0'
    assert out[3] == 'laptop  last ship never'
    footer = [line for line in out if line.startswith('last ingest')]
    assert len(footer) == 1
    assert footer[0].endswith(' ok, 0 parse errors')
    assert footer[0].startswith(f'last ingest {datetime.now(UTC):%Y-%m-%d} ')
    assert out[-1].startswith('quiet nights in a row: ')


def test_status_empty_db(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    out = status(capsys)
    assert 'last ingest never' in out
    assert 'quiet nights in a row: 0' in out


def test_quiet_nights_three_in_a_row(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    for day in ('2026-11-01', '2026-11-02', '2026-11-03'):
        run(db, day)
    assert 'quiet nights in a row: 3' in status(capsys)


def test_quiet_nights_alert_on_middle_day(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    for day in ('2026-11-01', '2026-11-02', '2026-11-03'):
        run(db, day)
    alert(db, '2026-11-02')
    assert 'quiet nights in a row: 1' in status(capsys)


def test_quiet_nights_gap_breaks_streak(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    run(db, '2026-11-01')
    run(db, '2026-11-03')
    assert 'quiet nights in a row: 1' in status(capsys)


def test_quiet_nights_errors_and_running_break(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    run(db, '2026-11-01')
    run(db, '2026-11-02', errors=1)
    run(db, '2026-11-03')
    assert 'quiet nights in a row: 1' in status(capsys)
    run(db, '2026-11-04', state='running')
    assert 'quiet nights in a row: 0' in status(capsys)
