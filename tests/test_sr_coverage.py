"""Acceptance tests for aggregate collection coverage; all records are synthetic."""

import fcntl
import json
import os
import pty
import re
import select
import struct
import subprocess
import sys
import termios
import time

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli
from tests.conftest import CliEnv


def first(row: tuple | None) -> int:
    assert row is not None
    return row[0]


def record_call(conn: psycopg.Connection, host: str, source: str) -> None:
    file_id = first(
        conn.execute(
            'insert into file_versions (host, source, rel_path, sha256) '
            "values (%s, %s, 'synthetic', 'synthetic') returning id",
            (host, source),
        ).fetchone()
    )
    session = first(
        conn.execute(
            'insert into sessions (host, source, source_session_id, started_at, file_version_id) '
            "values (%s, %s, 'synthetic', now(), %s) returning id",
            (host, source, file_id),
        ).fetchone()
    )
    turn = first(
        conn.execute(
            'insert into turns (session_id, source, source_turn_id, seq, role, file_version_id) '
            "values (%s, %s, 'synthetic', 1, 'assistant', %s) returning id",
            (session, source, file_id),
        ).fetchone()
    )
    conn.execute(
        'insert into tool_calls (turn_id, source, source_call_id, name, ts, outcome, file_version_id) '
        "values (%s, %s, 'synthetic', 'synthetic', now(), 'ok', %s)",
        (turn, source, file_id),
    )


def seed(conn: psycopg.Connection) -> None:
    conn.execute("insert into raw_files (sha256, size, archive_path) values ('synthetic', 1, '/synthetic')")
    record_call(conn, 'desk', 'codex')
    conn.execute(
        "insert into pull_attempts (host, started_at, status, error) values ('laptop', now(), 'unreachable', 'synthetic')"
    )
    event = first(
        conn.execute(
            'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
            "values ('desk', 'approval', 'synthetic', '{}', 'synthetic') returning id"
        ).fetchone()
    )
    case = first(
        conn.execute(
            "insert into decision_cases (event_id, kind) values (%s, 'approval') returning id", (event,)
        ).fetchone()
    )
    conn.execute(
        'insert into decision_predictions (case_id, probabilities, route, latency_ms) '
        'values (%s, \'{"read": {"noul": 0.9}}\', \'abstain\', 1)',
        (case,),
    )
    conn.execute(
        "insert into ships (host, shipped_at, sources) values ('desk', now(), %s)",
        (Jsonb({'pi': {'status': 'absent'}, 'codex': {'status': 'ok'}}),),
    )
    conn.commit()


def snapshot(conn: psycopg.Connection) -> list:
    return [
        list(conn.execute(query))
        for query in (
            'select * from ships order by host, shipped_at',
            'select * from pull_attempts order by id',
            'select * from file_versions order by id',
            'select * from ingest_runs order by id',
            'select * from sessions order by id',
            'select * from turns order by id',
            'select * from tool_calls order by id',
            'select * from shell_commands order by id',
            'select * from decision_events order by id',
            'select * from decision_cases order by id',
            'select * from decision_predictions order by id',
            'select * from approval_hosts order by host',
            'select * from approval_click_events order by namespace, host, kind, event_id',
        )
    ]


def run_json(capsys: pytest.CaptureFixture[str]) -> dict:
    assert cli.main(['lab', 'coverage', '--json']) == 0
    return json.loads(capsys.readouterr().out)


def coverage_terminal(home, width, expected_calls=1):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, width, 0, 0))
    process = subprocess.Popen(
        [sys.executable, '-m', 'brain_dongle.cli', 'lab', 'coverage'],
        cwd=home,
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env={**os.environ, 'HOME': str(home), 'TERM': 'xterm-256color', 'NO_COLOR': '1'},
    )

    def step(key=b''):
        if key:
            os.write(master, key)
        chunk = bytearray()
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                chunk.extend(os.read(master, 65536))
            elif chunk or process.poll() is not None:
                break
        return re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]', '', chunk.decode(errors='replace'))

    try:
        initial = step()
        assert 'Check sources' in initial and 'desk' in initial and f'{expected_calls} ' in initial, initial
        assert 'Codex' in initial and 'laptop' in initial
        for _ in range(4):
            selected = step(b'\x1bOB')
        assert 'laptop' in selected
        detail = step(b'\n')
        assert 'laptop' in detail and 'unreachable' in detail
        assert 'Check host' in detail
        help_text = step(b'?')
        assert 'Help' in help_text and 'unmatched' in help_text.lower() and 'shell history' in help_text.lower()
        assert 'unreachable' in step(b'\x1b')
        assert 'Check sources' in step(b'\x1b')
        step(b'q')
        assert process.wait(timeout=5) == 0
        return initial, detail
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        os.close(master)
        os.close(slave)


def test_walkthrough(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db)
    record_call(db, 'laptop', 'pi')
    db.commit()
    before = snapshot(db)
    assert cli.main(['lab', 'coverage']) == 0
    out = capsys.readouterr().out
    print(out)
    assert 'desk' in out and 'laptop' in out
    assert 'unreachable' in out and 'delegate' in out.lower()
    assert 'codex' in out.lower()
    initial, detail = coverage_terminal(cli_env.root, 80, expected_calls=2)
    print(initial, detail, sep='\n')
    assert snapshot(db) == before


def test_narrow_terminal(db: psycopg.Connection, cli_env: CliEnv) -> None:
    seed(db)
    before = snapshot(db)
    coverage_terminal(cli_env.root, 48)
    assert snapshot(db) == before


def test_empty_and_positive_days(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    value = run_json(capsys)
    assert value['hosts'] == []
    for invalid in ('0', '-1'):
        with pytest.raises(SystemExit):
            cli.main(['lab', 'coverage', '--days', invalid])


def test_configured_seen_and_aggregate_only(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text('[hosts.sleeping]\nmax_silent_nights = 3\n')
    seed(db)
    before = snapshot(db)
    value = run_json(capsys)
    assert {h['host'] for h in value['hosts']} == {'sleeping', 'desk', 'laptop'}
    rendered = json.dumps(value)
    assert 'synthetic' not in rendered
    assert 'unreachable' in rendered and 'codex' in rendered
    assert snapshot(db) == before


def test_counts_and_receipts(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db)
    db.execute(
        "insert into approval_hosts (host, credential_hash, enrolled_at) values ('desk', 'synthetic', now() - interval '30 days')"
    )
    db.execute(
        'insert into approval_click_events (namespace, host, kind, event_id, occurred_at, payload, deliveries) '
        "values ('live', 'desk', 'tool_decision', 'one', now(), '{\"source\": \"user\"}', 3), "
        "('fixture', 'desk', 'tool_decision', 'two', now(), '{\"source\": \"user\"}', 1), "
        "('live', 'desk', 'tool_decision', 'old', now() - interval '8 days', '{\"source\": \"user\"}', 1)"
    )
    for name, probabilities, latency, error in (
        ('score', '{"delegate":{"noul":0.8}}', 12, None),
        ('pending', None, None, 'synthetic pending'),
        ('failed', None, 12, 'synthetic failure'),
    ):
        event = first(
            db.execute(
                'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
                "values ('desk', 'approval', %s, '{}', 'synthetic') returning id",
                (name,),
            ).fetchone()
        )
        case = first(
            db.execute(
                "insert into decision_cases (event_id, kind) values (%s, 'approval') returning id", (event,)
            ).fetchone()
        )
        db.execute(
            'insert into decision_predictions (case_id, probabilities, latency_ms, route, error) '
            "values (%s, %s, %s, 'abstain', %s)",
            (case, probabilities, latency, error),
        )
    db.commit()
    before = snapshot(db)
    value = run_json(capsys)
    assert snapshot(db) == before
    desk = next(h for h in value['hosts'] if h['host'] == 'desk')
    codex = next(s for s in desk['sources'] if s['source'] == 'codex')
    assert codex['sessions'] == 1
    assert codex['calls'] == 1
    assert codex['outcomes']['ok'] == 1
    assert desk['approvals']['requests'] == 4
    assert desk['approvals']['pending'] == 1
    assert desk['approvals']['failed'] == 1
    assert desk['unmatched_reports'] == 1
    assert desk['approvals']['missing_delegate'] == 1
    assert desk['approvals']['valid_delegate'] == 1
    assert desk['receipts']['tool_decision']['user'] == 1
    assert 'verified click' not in json.dumps(value).lower()


def test_plain_and_json_agree(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db)
    before = snapshot(db)
    value = run_json(capsys)
    assert cli.main(['lab', 'coverage']) == 0
    plain = capsys.readouterr().out
    for host in value['hosts']:
        assert host['host'] in plain
        for source in host['sources']:
            assert source['source'] in plain
    assert 'calls 1' in plain and 'known decisions 0' in plain
    assert snapshot(db) == before


def test_native_time_and_file_links(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db)
    other_file = first(
        db.execute(
            'insert into file_versions (host, source, rel_path, sha256, seen_at, parsed_at, parse_error) '
            "values ('desk', 'claude', 'synthetic', 'synthetic', now() - interval '8 days', now(), 'synthetic failure') "
            'returning id'
        ).fetchone()
    )
    turn = first(db.execute('select id from turns').fetchone())
    db.execute(
        'insert into tool_calls (turn_id, source, source_call_id, name, ts, file_version_id) values '
        "(%s, 'codex', 'undated', 'synthetic', null, (select min(id) from file_versions)), "
        "(%s, 'codex', 'too-old', 'synthetic', now() - interval '8 days', (select min(id) from file_versions)), "
        "(%s, 'codex', 'future', 'synthetic', now() + interval '1 day', (select min(id) from file_versions)), "
        "(%s, 'codex', 'wrong-source', 'synthetic', now(), %s)",
        (turn, turn, turn, turn, other_file),
    )
    db.execute("insert into ingest_runs (status, parse_errors, error) values ('failed', 1, 'synthetic failure')")
    db.commit()
    value = run_json(capsys)
    desk = next(host for host in value['hosts'] if host['host'] == 'desk')
    sources = {row['source']: row for row in desk['sources']}
    assert sources['codex']['calls'] == 1
    assert sources['codex']['undated_calls'] == 1
    assert sources['codex']['link_gaps'] == 1
    assert sources['claude']['status'] == 'stale'
    assert sources['claude']['parse_errors'] == 1
    assert sources['pi']['status'] == 'absent'
    assert sources['atuin']['status'] == 'unknown'
    assert value['ingest']['status'] == 'failed'
    assert 'synthetic' not in json.dumps(value)


def test_report_linkage_and_enrollment(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db)
    db.execute(
        'insert into approval_hosts (host, credential_hash, enrolled_at) values '
        "('desk', 'synthetic-desk', now() - interval '2 days'), "
        "('laptop', 'synthetic-laptop', now() - interval '2 days')"
    )
    payload = Jsonb(
        {
            'session_id': 'synthetic',
            'call_id': 'synthetic',
            'source': 'reviewer',
            'decision': 'approved',
        }
    )
    db.execute(
        'insert into approval_click_events (namespace, host, kind, event_id, occurred_at, payload, deliveries) values '
        "('live', 'desk', 'tool_decision', 'matched', now(), %s, 4), "
        "('live', 'desk', 'tool_decision', 'before-enrollment', now() - interval '3 days', %s, 1), "
        "('live', 'laptop', 'tool_decision', 'other-host', now(), %s, 1)",
        (payload, payload, payload),
    )
    db.execute(
        "insert into file_versions (host, source, rel_path, sha256) values ('desk', 'atuin', 'synthetic', 'synthetic')"
    )
    db.execute(
        'insert into shell_commands (host, source_command_id, ts, command, file_version_id) '
        "select host, 'synthetic', now(), 'synthetic command', id from file_versions where source = 'atuin'"
    )
    db.commit()
    before = snapshot(db)
    value = run_json(capsys)
    hosts = {host['host']: host for host in value['hosts']}
    desk = hosts['desk']
    sources = {row['source']: row for row in desk['sources']}
    assert sources['codex']['known_decisions'] == 1
    assert sources['atuin']['commands'] == 1
    assert sources['atuin']['calls'] == 0
    assert desk['unmatched_reports'] == 0
    assert desk['receipts']['tool_decision']['reviewer'] == 1
    assert hosts['laptop']['unmatched_reports'] == 1
    assert 'synthetic' not in json.dumps(value)
    assert cli.main(['lab', 'coverage']) == 0
    plain = capsys.readouterr().out
    assert 'known decisions 1' in plain and 'shell commands 1' in plain
    assert snapshot(db) == before
