import json
import os
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli, reflect
from brain_dongle.alert import clean
from tests.conftest import CliEnv
from tests.episode_fixtures import mk_session, mk_turn
from tests.fakeslack import FakeSlack

NOW_ISO = '2026-12-10T12:00:00Z'
NOW = datetime.fromisoformat(NOW_ISO)
CONFIG = '[hosts.box]\nmax_silent_nights = 1\n\n[hosts.laptop]\nmax_silent_nights = 3\n'
EMBED = 'embed_url = "http://embed.invalid:8082/v1/"\nembed_model = "synthetic-embed"\n'
TOKEN = 'xoxb-synthetic'
CHANNEL = 'CFAKE00001'


def hours_ago(h: float) -> datetime:
    return NOW - timedelta(hours=h)


def run_row(
    db: psycopg.Connection, started_h: float, status: str = 'ok', errors: int = 0, error: str | None = None
) -> int:
    row = db.execute(
        'insert into ingest_runs (started_at, status, parse_errors, error) values (%s, %s, %s, %s) returning id',
        (hours_ago(started_h), status, errors, error),
    ).fetchone()
    assert row is not None
    return row[0]


def ship(db: psycopg.Connection, host: str, ago_h: float, sources: object = None) -> None:
    db.execute(
        'insert into ships (host, shipped_at, sources) values (%s, %s, %s::jsonb)',
        (host, hours_ago(ago_h), json.dumps(sources if sources is not None else {})),
    )


def healthy(db: psycopg.Connection) -> None:
    run_row(db, 10)
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)


def alert(*extra: str) -> int:
    return cli.main(['alert', '--now', NOW_ISO, *extra])


def lines(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def rows(db: psycopg.Connection) -> list[tuple[str, str | None, str, bool, datetime]]:
    return db.execute('select kind, host, message, delivered, sent_at from alerts order by id').fetchall()


@pytest.fixture(autouse=True)
def config(cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch) -> CliEnv:
    cli_env.config.write_text(CONFIG)
    monkeypatch.delenv('SERVICE_RESULT', raising=False)
    monkeypatch.delenv('EXIT_STATUS', raising=False)
    monkeypatch.delenv('MONITOR_SERVICE_RESULT', raising=False)
    monkeypatch.delenv('MONITOR_EXIT_STATUS', raising=False)
    return cli_env


def test_all_healthy_is_silent(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    healthy(db)
    assert alert() == 0
    assert capsys.readouterr().out == ''
    assert rows(db) == []


def test_failed_run_gets_only_its_line(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 5, 'failed', errors=4, error='boom\nsecond line')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest failed: boom']


def test_running_unfinished_and_live(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    rid = run_row(db, 7, 'running')
    assert alert('--dry-run') == 0
    assert lines(capsys) == [f'ingest did not finish (run {rid})']
    db.execute('delete from ingest_runs')
    run_row(db, 1, 'running')
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_stale_failed_run_is_only_no_ingest(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 30, 'failed', error='old failure')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest has not run since 2026-12-09 06:00 UTC']


def test_unit_failed(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 24)
    monkeypatch.setenv('SERVICE_RESULT', 'exit-code')
    monkeypatch.setenv('EXIT_STATUS', '1')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest unit failed: exit-code (exit 1)']
    monkeypatch.setenv('SERVICE_RESULT', 'success')
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_unit_failed_from_monitor_variables(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 24)
    monkeypatch.setenv('MONITOR_SERVICE_RESULT', 'exit-code')
    monkeypatch.setenv('MONITOR_EXIT_STATUS', '1')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest unit failed: exit-code (exit 1)']


def test_unit_failed_not_added_to_failed_run(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 3, 'failed', error='x')
    monkeypatch.setenv('SERVICE_RESULT', 'exit-code')
    monkeypatch.setenv('EXIT_STATUS', '1')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest failed: x']


def test_source_error_text_is_sanitised(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    ship(db, 'box', 2, {'atuin': {'status': 'error', 'error': 'rsync \x1b[31mexit 23\x07\nsecret second line'}})
    assert alert('--dry-run') == 0
    out = lines(capsys)
    assert out == ['box: atuin failed: rsync [31mexit 23']
    assert not any(ord(c) < 32 for c in out[0])


def test_source_error_caps_and_missing_key(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    ship(db, 'box', 2, {'a': {'status': 'error'}, 'b': {'status': 'error', 'error': 'x' * 500}, 'c': 'junk'})
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box: a failed: unknown', 'box: b failed: ' + 'x' * 200]


def test_silent_laptop_thresholds(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'box', 2)
    ship(db, 'laptop', 2 * 24 + 1)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []
    db.execute("delete from ships where host = 'laptop'")
    ship(db, 'laptop', 3 * 24)  # exactly 3 nights: not strictly greater
    assert alert('--dry-run') == 0
    assert lines(capsys) == []
    db.execute("delete from ships where host = 'laptop'")
    ship(db, 'laptop', 4 * 24 + 1)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['laptop has not been pulled for 4 nights (last 2026-12-06)']


def test_silent_always_on_host(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    ship(db, 'box', 2 * 24 + 1)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has not been pulled for 2 nights (last 2026-12-08)']


def test_never_shipped(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled']


def test_parse_errors(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 10, 'ok', errors=2)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest: 2 parse errors']


def test_no_ingest_window(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 27)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest has not run since 2026-12-09 09:00 UTC']
    db.execute('delete from ingest_runs')
    run_row(db, 25)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_never_ingested(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest has not run since never']


def test_naive_now_is_utc(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    healthy(db)
    assert cli.main(['alert', '--now', '2026-12-10T12:00:00', '--dry-run']) == 0
    assert lines(capsys) == []


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    f = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    yield f
    f.close()


def set_slack(env: CliEnv, token: str | None = TOKEN, channel: str | None = CHANNEL) -> None:
    """Point the config at a secrets file (with the token, or empty) and, if given, a channel."""
    secrets = env.root / 'secrets.toml'
    secrets.write_text(f'slack_bot_token = "{token}"\n' if token else '')
    head = f'secrets_file = "{secrets}"\n' + (f'slack_channel = "{channel}"\n' if channel else '')
    env.config.write_text(head + CONFIG)


def broken_night(db: psycopg.Connection) -> None:
    """Newest run failed, box never shipped, laptop silent: three lines."""
    ship(db, 'laptop', 5 * 24)
    run_row(db, 3, 'failed', error='boom')


def test_post_delivers_and_records(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    set_slack(config)
    broken_night(db)
    assert alert() == 0
    out = lines(capsys)
    expected = [
        'ingest failed: boom',
        'box has never been pulled',
        'laptop has not been pulled for 5 nights (last 2026-12-05)',
    ]
    assert out == expected
    assert len(fake.calls) == 1
    method, fields, auth = fake.calls[0]
    assert method == 'chat.postMessage'
    assert fields['channel'] == CHANNEL
    assert fields['text'] == 'braindongle\n' + '\n'.join(expected)
    assert auth == f'Bearer {TOKEN}'
    assert rows(db) == [
        ('ingest_failed', None, expected[0], True, NOW),
        ('silent_host', 'box', expected[1], True, NOW),
        ('silent_host', 'laptop', expected[2], True, NOW),
    ]


def test_post_uses_the_configured_channel(db: psycopg.Connection, config: CliEnv, fake: FakeSlack) -> None:
    set_slack(config, channel='CFAKE00002')
    broken_night(db)
    assert alert() == 0
    assert [c[1]['channel'] for c in fake.calls] == ['CFAKE00002']


def test_kinds(db: psycopg.Connection, config: CliEnv, fake: FakeSlack) -> None:
    set_slack(config)
    ship(db, 'box', 2, {'x': {'status': 'error', 'error': 'bad'}})
    ship(db, 'laptop', 2)
    run_row(db, 10, 'ok', errors=1)
    assert alert() == 0
    assert [(r[0], r[1]) for r in rows(db)] == [('parse_errors', None), ('source_error', 'box')]
    db.execute('delete from alerts')
    db.execute('delete from ingest_runs')
    assert alert() == 0
    assert [(r[0], r[1]) for r in rows(db)] == [('no_ingest', None), ('source_error', 'box')]


def assert_not_delivered(db: psycopg.Connection, capsys: pytest.CaptureFixture[str], reason: str) -> None:
    assert alert() == 1
    cap = capsys.readouterr()
    assert cap.err == f'bdongle alert: not delivered: {reason}\n'
    assert TOKEN not in cap.out + cap.err
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_slack_error_is_not_delivered(
    db: psycopg.Connection, config: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    f = FakeSlack(error='not_in_channel')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    try:
        set_slack(config)
        broken_night(db)
        assert_not_delivered(db, capsys, 'slack post failed: not_in_channel')
    finally:
        f.close()


def test_refused_connection(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    set_slack(config)
    fake.close()
    broken_night(db)
    assert_not_delivered(db, capsys, 'slack post failed: URLError')


def test_no_token_in_secrets(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    set_slack(config, token=None)
    broken_night(db)
    assert_not_delivered(db, capsys, 'no slack_bot_token in secrets')
    assert fake.calls == []


def test_no_secrets_configured(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(f'slack_channel = "{CHANNEL}"\n' + CONFIG)
    broken_night(db)
    assert_not_delivered(db, capsys, 'no slack_bot_token in secrets')
    assert fake.calls == []


def test_no_channel(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    set_slack(config, channel=None)
    broken_night(db)
    assert_not_delivered(db, capsys, 'no slack_channel configured')
    assert fake.calls == []


def test_dry_run_no_post_no_rows(db: psycopg.Connection, config: CliEnv, fake: FakeSlack) -> None:
    set_slack(config)
    broken_night(db)
    assert alert('--dry-run') == 0
    assert fake.calls == []
    assert rows(db) == []


def test_healthy_does_not_post(db: psycopg.Connection, config: CliEnv, fake: FakeSlack) -> None:
    set_slack(config)
    healthy(db)
    assert alert() == 0
    assert fake.calls == []
    assert rows(db) == []


def test_unreachable_database(
    config: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv('BDONGLE_DATABASE_URL', 'postgresql://127.0.0.1:1/nodb?connect_timeout=2')
    assert alert('--dry-run') == 1
    cap = capsys.readouterr()
    assert cap.out == ''
    assert len(cap.err.strip().splitlines()) == 1


def test_naive_now_not_read_as_local_time(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    # Read as New York time, 12:00 is 17:00Z and this 25 h old run would fall outside the 26 h window.
    old = os.environ.get('TZ')
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    try:
        ship(db, 'box', 2)
        ship(db, 'laptop', 2)
        run_row(db, 25)
        assert cli.main(['alert', '--now', '2026-12-10T12:00:00', '--dry-run']) == 0
        assert lines(capsys) == []
    finally:
        if old is None:
            monkeypatch.delenv('TZ')
        else:
            monkeypatch.setenv('TZ', old)
        time.tzset()


def test_unit_failed_without_exit_status(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ship(db, 'box', 2)
    ship(db, 'laptop', 2)
    run_row(db, 24)
    monkeypatch.setenv('SERVICE_RESULT', 'timeout')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest unit failed: timeout (exit ?)']


def test_clean_edge_cases() -> None:
    assert clean('\nreal error') == 'real error'
    assert clean('  \n\nx\ny') == 'x'
    assert clean('') == ''


def test_null_errors_print_unknown(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    ship(db, 'laptop', 2)
    ship(db, 'box', 2, {'a': {'status': 'error', 'error': None}})
    run_row(db, 3, 'failed', error=None)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['ingest failed: unknown', 'box: a failed: unknown']


def set_credential(env: CliEnv, content: str | None, name: str = 'secrets') -> Path:
    """Write the secrets credential into a temp CREDENTIALS_DIRECTORY (nothing when content is None)."""
    cred_dir = env.root / 'creds'
    cred_dir.mkdir(exist_ok=True)
    if content is not None:
        (cred_dir / name).write_text(content)
    env.config.write_text(f'slack_channel = "{CHANNEL}"\nsecrets_credential = "{name}"\n' + CONFIG)
    return cred_dir


def test_credential_delivers_and_records(
    db: psycopg.Connection, config: CliEnv, fake: FakeSlack, monkeypatch: pytest.MonkeyPatch
) -> None:
    cred_dir = set_credential(config, f'slack_bot_token = "{TOKEN}"\n')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(cred_dir))
    broken_night(db)
    assert alert() == 0
    assert len(fake.calls) == 1
    assert fake.calls[0][2] == f'Bearer {TOKEN}'
    assert [r[3] for r in rows(db)] == [True, True, True]


def test_credential_without_directory_env_fails_quietly(
    db: psycopg.Connection,
    config: CliEnv,
    fake: FakeSlack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    set_credential(config, f'slack_bot_token = "{TOKEN}"\n')
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    broken_night(db)
    assert_not_delivered(db, capsys, 'secrets credential unavailable: CREDENTIALS_DIRECTORY is not set')
    assert fake.calls == []


def attempt(db: psycopg.Connection, host: str, status: str, error: str | None = None, ago_h: float = 5) -> None:
    db.execute(
        'insert into pull_attempts (host, started_at, status, error) values (%s, %s, %s, %s)',
        (host, hours_ago(ago_h), status, error),
    )


def test_silent_host_names_unreachable_attempt(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    ship(db, 'box', 2 * 24 + 1)
    attempt(db, 'box', 'unreachable', 'ssh: connect to host box port 22: Connection timed out')
    assert alert('--dry-run') == 0
    assert lines(capsys) == [
        (
            'box has not been pulled for 2 nights (last 2026-12-08); '
            'last attempt 2026-12-10 07:00 UTC unreachable: ssh: connect to host box port 22: Connection timed out'
        )
    ]


def test_silent_host_newer_ok_attempt_no_suffix(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    ship(db, 'box', 2 * 24 + 1)
    attempt(db, 'box', 'unreachable', 'nope', ago_h=30)
    attempt(db, 'box', 'ok', ago_h=40)  # higher id wins even though older
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has not been pulled for 2 nights (last 2026-12-08)']


def test_never_pulled_with_failed_attempt(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    attempt(db, 'box', 'failed', 'bad\x07 thing\nsecond')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled; last attempt 2026-12-10 07:00 UTC failed: bad thing']


def test_running_attempt_counts_and_empty_error_has_no_colon(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    run_row(db, 10)
    ship(db, 'laptop', 2)
    attempt(db, 'box', 'running')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled; last attempt 2026-12-10 07:00 UTC running']
    db.execute("delete from pull_attempts where host = 'box'")
    attempt(db, 'box', 'failed', '  \n  ')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled; last attempt 2026-12-10 07:00 UTC failed']
    db.execute("update pull_attempts set error = null where host = 'box'")
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled; last attempt 2026-12-10 07:00 UTC failed']


def test_attempt_on_unconfigured_host_adds_no_alert(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    healthy(db)
    attempt(db, 'ghost', 'failed', 'x')
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_attempt_stamp_is_utc_whatever_the_session_zone(
    db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('PGTZ', 'America/New_York')  # the CLI connects after this, so its session is New York
    run_row(db, 10)
    ship(db, 'laptop', 2)
    attempt(db, 'box', 'failed', 'boom', ago_h=5)  # 07:00 UTC is 02:00 in New York
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['box has never been pulled; last attempt 2026-12-10 07:00 UTC failed: boom']


def episode(db: psycopg.Connection, tag: str, built_h: float, embedded_for: str | None = None) -> None:
    """One episode built `built_h` hours ago; with `embedded_for`, embedded for that model."""
    session = mk_session(db, f'sess-{tag}')
    ask = mk_turn(db, session, 1, 'user', 'synthetic ask')
    sha = None
    if embedded_for is not None:
        sha = f'sha-{tag}'
        vec = '[1' + ',0' * 2047 + ']'
        db.execute(
            'insert into embeddings (text_sha256, model, embedding) values (%s, %s, %s::public.halfvec)',
            (sha, embedded_for, vec),
        )
    db.execute(
        'insert into episodes (session_id, ask_turn_id, seq, ask_text, first_seq, last_seq, turns, tool_calls,'
        ' corrections, built_at, embed_sha256) values (%s, %s, 1, %s, 1, 1, 1, 0, 0, %s, %s)',
        (session, ask, 'synthetic ask', hours_ago(built_h), sha),
    )


def test_embed_behind_after_48_hours(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'a', 49)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['embedding behind: 1 episodes waiting since 2026-12-08']


def test_embed_not_behind_at_47_hours(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'a', 47)
    assert alert() == 0
    assert capsys.readouterr().out == ''
    assert rows(db) == []


def test_embedded_for_another_model_counts_as_waiting(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'a', 49, embedded_for='some-other-model')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['embedding behind: 1 episodes waiting since 2026-12-08']


def test_embed_not_configured_no_alert(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    healthy(db)
    episode(db, 'a', 49)
    assert alert() == 0
    assert capsys.readouterr().out == ''
    assert rows(db) == []


def test_embedded_old_episode_is_not_waiting(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'a', 72, embedded_for='synthetic-embed')
    assert alert() == 0
    assert capsys.readouterr().out == ''
    assert rows(db) == []


def test_embed_behind_counts_and_dates_the_oldest(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'a', 72)
    episode(db, 'b', 120)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['embedding behind: 2 episodes waiting since 2026-12-05']


def test_one_embedded_episode_does_not_hide_a_waiting_one(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(EMBED + CONFIG)
    healthy(db)
    episode(db, 'done', 72, embedded_for='synthetic-embed')
    episode(db, 'waiting', 49)
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['embedding behind: 1 episodes waiting since 2026-12-08']


LLM = 'llm_url = "http://llm.invalid/v1/"\nllm_model = "fake-llm"\n'


def ready_episode(db: psycopg.Connection, tag: str) -> None:
    """An episode that ended 30 hours ago and has no reflection."""
    episode(db, tag, 1)
    db.execute('update episodes set ended_at = %s where ask_text = %s', (hours_ago(30), 'synthetic ask'))


def dream_run(db: psycopg.Connection, started_h: float, status: str = 'ok', reflected: int = 0) -> None:
    db.execute(
        'insert into dream_runs (started_at, finished_at, status, model, prompt_version, reflected)'
        " values (%s, %s, %s, 'fake-llm', %s, %s)",
        (hours_ago(started_h), hours_ago(started_h - 1), status, reflect.PROMPT_VERSION, reflected),
    )


def test_dream_progress_recently_is_no_alert(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 10, reflected=5)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_dream_stuck_after_three_days(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 72, reflected=5)
    dream_run(db, 10, status='failed')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['dreaming stuck: 1 episodes waiting, last progress 2026-12-07']


def test_dream_ok_run_counts_as_progress(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 10, status='ok', reflected=0)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_dream_never_ran(db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['dreaming stuck: 1 episodes waiting, last progress never']


def test_dream_no_ready_episodes_no_alert(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_dream_check_needs_llm_model(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    healthy(db)
    ready_episode(db, 'a')
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_dream_stopped_run_with_reflections_is_progress(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 10, status='stopped', reflected=5)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []


def test_dream_grace_is_48_hours(db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 30, reflected=5)
    assert alert('--dry-run') == 0
    assert lines(capsys) == []
    dream_run(db, 50, reflected=5)
    db.execute('delete from dream_runs where started_at = %s', (hours_ago(30),))
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['dreaming stuck: 1 episodes waiting, last progress 2026-12-08']


def test_dream_progress_of_another_model_does_not_count(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    config.config.write_text(LLM + CONFIG)
    healthy(db)
    ready_episode(db, 'a')
    dream_run(db, 10, reflected=5)
    db.execute("update dream_runs set model = 'other-model'")
    assert alert('--dry-run') == 0
    assert lines(capsys) == ['dreaming stuck: 1 episodes waiting, last progress never']


@pytest.mark.parametrize(
    ('now', 'silent'),
    [
        ('2026-12-06T08:00:00Z', False),  # Sunday 03:00 in New York: inside the weekend
        ('2026-12-07T08:00:00Z', False),  # Monday 03:00, the Monday pulls failed: 26 h outside the pattern
        ('2026-12-08T08:00:00Z', True),  # Tuesday 03:00, still nothing: 50 h outside the pattern
    ],
)
def test_skipped_time_is_not_silent(
    db: psycopg.Connection,
    capsys: pytest.CaptureFixture[str],
    config: CliEnv,
    monkeypatch: pytest.MonkeyPatch,
    now: str,
    silent: bool,
) -> None:
    """A work laptop off from Friday night to Monday morning, last pulled Friday 01:00 in New York."""
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    try:
        config.config.write_text('[hosts.box]\nmax_silent_nights = 1\nskip = ["* * * * sat,sun"]\n')
        db.execute("insert into ships (host, shipped_at, sources) values ('box', '2026-12-04T06:00:00Z', '{}')")
        assert cli.main(['alert', '--now', now, '--dry-run']) == 0
        box = [line for line in lines(capsys) if line.startswith('box ')]
        assert bool(box) == silent
    finally:
        monkeypatch.undo()
        time.tzset()
