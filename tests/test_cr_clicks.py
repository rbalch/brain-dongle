"""Synthetic acceptance checks for fresh approval evidence."""

import importlib
import io
import json
import select
import subprocess
import sys
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from uuid import uuid4

import httpx2
import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import approval_hosts, cli, config, db, server
from tests.conftest import CliEnv
from tests.test_cr_observations import REQUEST, TOKEN

VERSION = 'codex-cli 0.178.0'
SENTINEL = 'never-forward-telemetry-sentinel'
EVIDENCE = '/approval-evidence'


def event(kind: str, call: str = 'call-1', **changes: object) -> dict:
    value = {
        'kind': kind,
        'event_id': str(uuid4()),
        'session_id': 'session-1',
        'turn_id': 'turn-1',
        'call_id': call,
        'cwd': '/synthetic/project',
        'command': 'make test',
        'version': VERSION,
        'time': datetime.now(UTC).isoformat(),
        'source': 'user',
        'decision': 'approved',
        'single_use': True,
    }
    value.update(changes)
    return value


def submit(conn: psycopg.Connection, *events: dict, host: str = 'demo') -> None:
    clicks = importlib.import_module('brain_dongle.clicks')

    for item in events:
        clicks.record(conn, host, item, source_proven=True)


def stream(conn: psycopg.Connection, host: str = 'demo') -> tuple[list, list]:
    clicks = importlib.import_module('brain_dongle.clicks')

    return clicks.votes(conn, host), clicks.exclusions(conn, host)


def triple(call: str, **changes: object) -> list[dict]:
    pre = event('pre_tool_use', call)
    permission = event('permission_request', call)
    permission.pop('call_id')
    return [pre, permission, event('tool_decision', call, **changes)]


def test_three_distinct_and_delayed(db: psycopg.Connection) -> None:
    first = triple('call-0')
    submit(db, *first[:2])
    for number in range(1, 3):
        submit(db, *triple(f'call-{number}'))
    submit(db, first[2], first[2])
    votes, excluded = stream(db)
    assert [vote['call_id'] for vote in votes] == ['call-0', 'call-1', 'call-2']
    assert all(vote['decision'] == 'approved' for vote in votes)
    assert all(len(vote['evidence']) == 3 and vote['source'] == 'user' and vote['time'] for vote in votes)
    assert [item['reason'] for item in excluded] == ['duplicate']


@pytest.mark.parametrize(
    'case',
    [
        'cached',
        'reviewer',
        'hook',
        'config',
        'timeout',
        'cancelled',
        'missing_id',
        'missing_decision_id',
        'wrong_turn',
        'wrong_action',
        'wrong_identity',
        'unsupported',
        'ambiguous',
    ],
)
def test_excluded_cases(db: psycopg.Connection, case: str) -> None:
    pre, permission, decision = triple('call-1')
    if case == 'cached':
        decision['single_use'] = False
    elif case in ('reviewer', 'hook', 'config'):
        decision['source'] = case
    elif case in ('timeout', 'cancelled'):
        decision['decision'] = case
    elif case == 'missing_id':
        pre.pop('call_id')
    elif case == 'missing_decision_id':
        decision.pop('call_id')
    elif case == 'wrong_turn':
        decision['turn_id'] = 'another-turn'
    elif case == 'wrong_action':
        decision['command'] = 'make other'
    elif case == 'wrong_identity':
        decision['git_remote'] = 'example.test/synthetic/other'
    elif case == 'unsupported':
        decision['version'] = 'codex-cli 0.0.0'
    else:
        rival, _, _ = triple('call-2')
        pre, permission, decision = triple('call-1')
        submit(db, rival)
    submit(db, pre, permission, decision)
    votes, excluded = stream(db)
    assert votes == []
    reason = 'missing_id' if case == 'missing_decision_id' else case
    assert reason in {item['reason'] for item in excluded}


def test_refusal_and_host_isolation(db: psycopg.Connection) -> None:
    submit(db, *triple('call-1', decision='denied'))
    assert len(stream(db)[0]) == 1
    assert 'denied' in json.dumps(stream(db)[0]).lower()
    assert stream(db, 'other')[0] == []
    submit(db, *triple('call-2'), host='other')
    assert len(stream(db)[0]) == 1


def test_concurrent_retry(cli_env: CliEnv) -> None:
    pre, permission, decision = triple('call-1')
    with db.connect(cli_env.url) as conn:
        submit(conn, pre, permission)
        conn.commit()

    def deliver(_: int) -> None:
        with db.connect(cli_env.url) as conn:
            submit(conn, decision)
            conn.commit()

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(deliver, range(8)))
    with db.connect(cli_env.url) as conn:
        assert len(stream(conn)[0]) == 1


def test_fixture_is_isolated(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    with db.connect(cli_env.url) as conn:
        submit(conn, *triple('real-case'))
        conn.commit()
        before = conn.execute(
            'select namespace, host, event_id from approval_click_events order by event_id'
        ).fetchall()
        assert len(before) == 3
    for _ in range(2):
        assert cli.main(['approvals', 'test', '--host', 'demo', '--fixture', 'human-clicks']) == 0
    with db.connect(cli_env.url) as conn:
        after = conn.execute('select namespace, host, event_id from approval_click_events order by event_id').fetchall()
        assert after == before
        assert len(stream(conn)[0]) == 1
    assert 'fixture' in capsys.readouterr().out.lower()


def test_walkthrough(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['approvals', 'test', '--host', 'demo', '--fixture', 'human-clicks']) == 0
    output = capsys.readouterr().out.lower()
    for line in (
        '3 distinct human approvals',
        'cached: 1',
        'duplicate: 1',
        'ambiguous: 1',
        '1 separate human refusal',
    ):
        assert line in output
    print(output, end='')


def test_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        cli.main(['approvals', 'test', '--help'])
    assert result.value.code == 0
    assert 'fixture' in capsys.readouterr().out


def test_late_old_decision_does_not_replace_newer_vote(db: psycopg.Connection) -> None:
    first, second = triple('old'), triple('new', decision='denied')
    submit(db, *second)
    submit(db, *first)
    votes, _ = stream(db)
    assert [(vote['call_id'], vote['decision']) for vote in votes] == [('old', 'approved'), ('new', 'denied')]


@pytest.fixture
def evidence_app(cli_env: CliEnv) -> Iterator[tuple[TestClient, dict[str, str], Path]]:
    with db.connect(cli_env.url) as conn:
        path = cli_env.root / 'private' / 'demo.token'
        token = 'd' * 43
        approval_hosts.write_credential(path, token)
        conn.execute(
            'insert into approval_hosts (host, credential_hash) values (%s,%s)', ('demo', approval_hosts.digest(token))
        )
    cli_env.config.write_text(
        'approvals_enabled = true\n'
        'approval_click_evidence = true\n'
        'decision_url = "http://127.0.0.1:1"\n'
        'decision_model = "synthetic-model"\n'
    )
    with TestClient(server.build_app(config.load(), TOKEN), client=('127.0.0.1', 43210)) as client:
        yield client, {'Authorization': 'Bearer ' + token}, path


def test_wrong_host_and_replay(evidence_app: tuple[TestClient, dict[str, str], Path], cli_env: CliEnv) -> None:
    client, auth, _ = evidence_app
    decision = event('tool_decision', host='demo')
    for wrong in ('other', None):
        assert client.post(EVIDENCE, json={**decision, 'host': wrong}, headers=auth).status_code == 403
    assert client.post(EVIDENCE, json=decision, headers={'Authorization': 'Bearer ' + TOKEN}).status_code == 401
    for _ in range(2):
        assert client.post(EVIDENCE, json=decision, headers=auth).status_code == 200
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select host, event_id from approval_click_events').fetchall() == [
            ('demo', decision['event_id'])
        ]
        assert stream(conn, 'other') == ([], [])
        assert stream(conn)[0] == []
        assert 'unproven' in {item['reason'] for item in stream(conn)[1]}


def test_offline_dgx_and_doctor(
    evidence_app: tuple[TestClient, dict[str, str], Path], cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    client, auth, _ = evidence_app
    assert client.post('/approve', headers=auth, json={**REQUEST, 'codex_version': VERSION}).json() == {}
    decision = event('tool_decision', host='demo', version='codex-cli 0.0.0')
    assert client.post(EVIDENCE, headers=auth, json=decision).status_code == 200
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select route, error from decision_predictions').fetchall() == [
            ('abstain', 'model request failed')
        ]
        assert stream(conn)[0] == []
    cli.main(['approvals', 'doctor', '--host', 'demo', '--reviewer', 'user'])
    output = capsys.readouterr().out.lower()
    assert 'click evidence: unavailable' in output
    assert 'unsupported' in output
    assert 'manual' in output


def test_evidence_disabled(evidence_app: tuple[TestClient, dict[str, str], Path], cli_env: CliEnv) -> None:
    _, auth, _ = evidence_app
    cli_env.config.write_text('approvals_enabled = true\n')
    with TestClient(server.build_app(config.load(), TOKEN), client=('127.0.0.1', 43210)) as client:
        response = client.post(EVIDENCE, json=event('tool_decision', host='demo'), headers=auth)
    assert response.status_code == 404


def otlp(*entries: dict[str, str]) -> dict:
    return {
        'resourceLogs': [
            {
                'scopeLogs': [
                    {
                        'logRecords': [
                            {
                                'timeUnixNano': '1800000000000000000',
                                'body': {'stringValue': SENTINEL},
                                'attributes': [
                                    {'key': key, 'value': {'stringValue': value}} for key, value in entry.items()
                                ],
                            }
                            for entry in entries
                        ]
                    }
                ],
            }
        ]
    }


def test_filters_telemetry_outbound(evidence_app: tuple[TestClient, dict[str, str], Path], cli_env: CliEnv) -> None:
    client, _, credential = evidence_app
    calls: list[tuple[str, bytes, int]] = []

    class Relay(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers['Content-Length']))
            response = client.post(self.path, content=body, headers=dict(self.headers))
            calls.append((self.path, body, response.status_code))
            self.send_response(response.status_code)
            self.end_headers()

        def log_message(self, format: str, *args: object) -> None:
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Relay) as relay:
        worker = Thread(target=relay.serve_forever, kwargs={'poll_interval': 0.01})
        worker.start()
        try:
            command = [
                sys.executable,
                '-m',
                'brain_dongle.cli',
                'approvals',
                'telemetry',
                '--host',
                'demo',
                '--credential-file',
                str(credential),
                '--url',
                f'http://127.0.0.1:{relay.server_port}',
                '--port',
                '0',
            ]
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as proc:
                try:
                    assert proc.stdout is not None
                    assert select.select([proc.stdout], [], [], 5)[0]
                    address = proc.stdout.readline().strip()
                    assert address.startswith('http://127.0.0.1:')
                    envelope = otlp(
                        {'event.name': 'codex.user_prompt', 'prompt': SENTINEL},
                        {
                            'event.name': 'codex.tool_decision',
                            'conversation.id': 'synthetic-session',
                            'app.version': '0.178.0',
                            'tool_name': 'exec_command',
                            'call_id': 'synthetic-call',
                            'decision': 'approved',
                            'source': 'User',
                            'unrelated': SENTINEL,
                            'transcript_path': '/synthetic/transcript.jsonl',
                        },
                    )
                    response = httpx2.post(address, json=envelope, timeout=5, trust_env=False)
                    assert response.status_code == 200
                    assert httpx2.post(address, json=envelope, timeout=5, trust_env=False).status_code == 200
                finally:
                    proc.terminate()
                    proc.wait(timeout=5)
        finally:
            relay.shutdown()
            worker.join(timeout=5)
    assert len(calls) == 2
    for path, body, status in calls:
        assert (path, status) == (EVIDENCE, 200)
        assert SENTINEL.encode() not in body and b'transcript' not in body
        assert json.loads(body)['call_id'] == 'synthetic-call'
    assert calls[0][1] == calls[1][1]
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from approval_click_events').fetchone() == (1,)
        assert stream(conn)[0] == []


def test_setup_prints_local_filter(
    evidence_app: tuple[TestClient, dict[str, str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(['approvals', 'setup', '--host', 'demo', '--client', 'codex']) == 0
    output = capsys.readouterr().out
    assert 'approvals telemetry' in output and 'http://127.0.0.1:4318/v1/logs' in output
    assert 'log_user_prompt = false' in output
    assert VERSION in output


def test_pretool_hook_and_permission_are_private(
    evidence_app: tuple[TestClient, dict[str, str], Path], cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, auth, credential = evidence_app
    seen = []

    async def deliver(url: str, token: str, payload: dict) -> None:
        assert auth == {'Authorization': f'Bearer {token}'}
        seen.append((url, payload))
        assert client.post('/' + url.rsplit('/', 1)[1], json=payload, headers=auth).status_code == 200

    monkeypatch.setattr('brain_dongle.commands.approvals._deliver', deliver)
    monkeypatch.setattr('brain_dongle.commands.approvals._installed_version', lambda: VERSION)
    monkeypatch.setenv('BDONGLE_APPROVAL_HOST', 'demo')
    monkeypatch.setenv('BDONGLE_APPROVAL_EVIDENCE', '1')
    monkeypatch.setenv('BDONGLE_APPROVAL_TOKEN_FILE', str(credential))
    for kind in ('PreToolUse', 'PermissionRequest'):
        body = json.dumps(
            {
                'hook_event_name': kind,
                'tool_name': 'Bash',
                'tool_input': {'command': 'make test', 'description': 'Synthetic description'},
                'tool_use_id': 'fixture-call-1',
                'session_id': 'synthetic-session',
                'turn_id': 'synthetic-turn',
                'cwd': str(cli_env.root),
                'transcript_path': '/synthetic/transcript.jsonl',
                'irrelevant': SENTINEL,
            }
        ).encode()

        class Stdin:
            buffer = io.BytesIO(body)

        monkeypatch.setattr(sys, 'stdin', Stdin())
        assert cli.main(['approvals', 'hook']) == 0
    assert [url.rsplit('/', 1)[1] for url, _ in seen] == ['approval-evidence', 'approve']
    assert 'transcript' not in json.dumps(seen) and SENTINEL not in json.dumps(seen)
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select kind from approval_click_events order by occurred_at').fetchall() == [
            ('pre_tool_use',),
            ('permission_request',),
        ]
