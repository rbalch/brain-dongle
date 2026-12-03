import json
import os
import socket
import threading
import time
from collections.abc import Iterator
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli
from brain_dongle.alert import clean
from tests.conftest import CliEnv

NOW_ISO = '2026-12-10T12:00:00Z'
NOW = datetime.fromisoformat(NOW_ISO)
CONFIG = '[hosts.box]\nmax_silent_nights = 1\n\n[hosts.laptop]\nmax_silent_nights = 3\n'
SECRET_PATH = '/services/T0SECRET/B0SECRET/xyzzy'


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


class Stub:
    def __init__(self, status: int) -> None:
        self.status = status
        self.posts: list[tuple[str, bytes, str | None]] = []
        self.methods: list[str] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
                stub.methods.append(self.command)
                stub.posts.append((self.path, body, self.headers.get('Content-Type')))
                self.send_response(stub.status)
                self.end_headers()
                self.wfile.write(b'ok')

            do_GET = do_POST
            do_PUT = do_POST

            def log_message(self, format: str, *args: object) -> None:
                pass

        self.server = HTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}{SECRET_PATH}'
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.closed = False

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()


@pytest.fixture
def stub_ok() -> Iterator[Stub]:
    s = Stub(200)
    yield s
    s.close()


@pytest.fixture
def stub_500() -> Iterator[Stub]:
    s = Stub(500)
    yield s
    s.close()


def set_webhook(env: CliEnv, content: str) -> Path:
    hook = env.root / 'webhook'
    hook.write_text(content)
    env.config.write_text(f'slack_webhook_file = "{hook}"\n' + CONFIG)
    return hook


def broken_night(db: psycopg.Connection) -> None:
    """Newest run failed, box never shipped, laptop silent: three lines."""
    ship(db, 'laptop', 5 * 24)
    run_row(db, 3, 'failed', error='boom')


def test_post_delivers_and_records(
    db: psycopg.Connection, config: CliEnv, stub_ok: Stub, capsys: pytest.CaptureFixture[str]
) -> None:
    set_webhook(config, stub_ok.url + '\n')
    broken_night(db)
    assert alert() == 0
    out = lines(capsys)
    expected = [
        'ingest failed: boom',
        'box has never been pulled',
        'laptop has not been pulled for 5 nights (last 2026-12-05)',
    ]
    assert out == expected
    assert len(stub_ok.posts) == 1
    path, body, ctype = stub_ok.posts[0]
    assert path == SECRET_PATH
    assert ctype is not None and ctype.startswith('application/json')
    assert json.loads(body) == {'text': 'braindongle\n' + '\n'.join(expected)}
    assert rows(db) == [
        ('ingest_failed', None, expected[0], True, NOW),
        ('silent_host', 'box', expected[1], True, NOW),
        ('silent_host', 'laptop', expected[2], True, NOW),
    ]


def test_kinds(db: psycopg.Connection, config: CliEnv, stub_ok: Stub) -> None:
    set_webhook(config, stub_ok.url)
    ship(db, 'box', 2, {'x': {'status': 'error', 'error': 'bad'}})
    ship(db, 'laptop', 2)
    run_row(db, 10, 'ok', errors=1)
    assert alert() == 0
    assert [(r[0], r[1]) for r in rows(db)] == [('parse_errors', None), ('source_error', 'box')]
    db.execute('delete from alerts')
    db.execute('delete from ingest_runs')
    assert alert() == 0
    assert [(r[0], r[1]) for r in rows(db)] == [('no_ingest', None), ('source_error', 'box')]


def test_post_500(db: psycopg.Connection, config: CliEnv, stub_500: Stub, capsys: pytest.CaptureFixture[str]) -> None:
    set_webhook(config, stub_500.url)
    broken_night(db)
    assert alert() == 1
    cap = capsys.readouterr()
    assert SECRET_PATH not in cap.out + cap.err and stub_500.url not in cap.out + cap.err
    assert cap.err.strip() != ''
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_refused_connection_hides_url(
    db: psycopg.Connection, config: CliEnv, stub_ok: Stub, capsys: pytest.CaptureFixture[str]
) -> None:
    set_webhook(config, stub_ok.url)
    stub_ok.close()
    broken_night(db)
    assert alert() == 1
    cap = capsys.readouterr()
    assert SECRET_PATH not in cap.out + cap.err and '127.0.0.1' not in cap.err
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_bad_scheme_hides_url(db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    set_webhook(config, 'ftp://example.invalid/services/T0SECRET/B0SECRET/xyzzy\n')
    broken_night(db)
    assert alert() == 1
    cap = capsys.readouterr()
    assert 'xyzzy' not in cap.out + cap.err and 'example.invalid' not in cap.err
    assert cap.err.strip() != ''
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_missing_webhook_file(db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    config.config.write_text(f'slack_webhook_file = "{config.root / "absent"}"\n' + CONFIG)
    broken_night(db)
    assert alert() == 1
    assert capsys.readouterr().err.strip() != ''
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_dry_run_no_post_no_rows(db: psycopg.Connection, config: CliEnv, stub_ok: Stub) -> None:
    set_webhook(config, stub_ok.url)
    broken_night(db)
    assert alert('--dry-run') == 0
    assert stub_ok.posts == []
    assert rows(db) == []


def test_healthy_does_not_post(db: psycopg.Connection, config: CliEnv, stub_ok: Stub) -> None:
    set_webhook(config, stub_ok.url)
    healthy(db)
    assert alert() == 0
    assert stub_ok.posts == []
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


def serve_raw(reply: bytes) -> tuple[socket.socket, int]:
    srv = socket.socket()
    srv.bind(('127.0.0.1', 0))
    srv.listen(5)

    def loop() -> None:
        while True:
            try:
                conn, _ = srv.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                try:
                    conn.recv(65536)
                    conn.sendall(reply)
                except OSError:
                    pass

    threading.Thread(target=loop, daemon=True).start()
    return srv, srv.getsockname()[1]


def assert_failed_delivery(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    assert alert() == 1
    cap = capsys.readouterr()
    assert 'SECRET' not in cap.out + cap.err
    assert 'Traceback' not in cap.err
    assert cap.err.strip() != ''
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_garbage_reply_is_a_failed_delivery(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    srv, port = serve_raw(b'garbage\r\n\r\n')
    try:
        set_webhook(config, f'http://127.0.0.1:{port}/SECRET')
        broken_night(db)
        assert_failed_delivery(db, capsys)
    finally:
        srv.close()


def test_url_with_space_is_a_failed_delivery(
    db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    set_webhook(config, 'http://127.0.0.1:9/SECRET part2')
    broken_night(db)
    assert_failed_delivery(db, capsys)


@pytest.mark.parametrize('code', [301, 302, 303])
def test_redirect_is_not_followed(
    code: int, db: psycopg.Connection, config: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    target = Stub(200)
    srv, port = serve_raw(f'HTTP/1.1 {code} Moved\r\nLocation: {target.url}\r\nContent-Length: 0\r\n\r\n'.encode())
    try:
        set_webhook(config, f'http://127.0.0.1:{port}/SECRET')
        broken_night(db)
        assert_failed_delivery(db, capsys)
        assert target.methods == []
        assert target.posts == []
    finally:
        srv.close()
        target.close()


def test_no_webhook_configured(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    broken_night(db)
    assert alert() == 1
    assert capsys.readouterr().err.strip() != ''
    assert [r[3] for r in rows(db)] == [False, False, False]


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


def set_credential(env: CliEnv, content: str | None, name: str = 'slack-webhook') -> Path:
    """Write the credential into a temp CREDENTIALS_DIRECTORY (nothing when content is None)."""
    cred_dir = env.root / 'creds'
    cred_dir.mkdir(exist_ok=True)
    if content is not None:
        (cred_dir / name).write_text(content)
    env.config.write_text(f'slack_webhook_credential = "{name}"\n' + CONFIG)
    return cred_dir


def test_credential_delivers_and_records(
    db: psycopg.Connection, config: CliEnv, stub_ok: Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    cred_dir = set_credential(config, stub_ok.url + '\n')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(cred_dir))
    broken_night(db)
    assert alert() == 0
    assert len(stub_ok.posts) == 1
    assert stub_ok.posts[0][0] == SECRET_PATH
    assert [r[3] for r in rows(db)] == [True, True, True]


def test_credential_without_directory_env_fails_quietly(
    db: psycopg.Connection,
    config: CliEnv,
    stub_ok: Stub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cred_dir = set_credential(config, stub_ok.url)
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    broken_night(db)
    assert alert() == 1
    cap = capsys.readouterr()
    assert cap.err.strip() != ''
    for secret in (SECRET_PATH, stub_ok.url, str(cred_dir), str(config.root)):
        assert secret not in cap.out + cap.err
    assert stub_ok.posts == []
    assert [r[3] for r in rows(db)] == [False, False, False]


def test_credential_file_missing_fails_quietly(
    db: psycopg.Connection,
    config: CliEnv,
    stub_ok: Stub,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    cred_dir = set_credential(config, None)
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(cred_dir))
    broken_night(db)
    assert alert() == 1
    cap = capsys.readouterr()
    assert cap.err.strip() != ''
    for secret in (SECRET_PATH, stub_ok.url, str(cred_dir), str(config.root)):
        assert secret not in cap.out + cap.err
    assert [r[3] for r in rows(db)] == [False, False, False]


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
