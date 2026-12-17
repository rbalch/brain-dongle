"""Acceptance coverage for authenticated, observation-only approval requests."""

import json
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, server
from brain_dongle.config import Config
from brain_dongle.db import default_migrations_dir, migrate
from tests.conftest import CliEnv, schema_url
from tests.fakesystemone import FakeSystemOne

TOKEN = 'synthetic-serve-token'
AUTH = {'Authorization': f'Bearer {TOKEN}'}
MARKER = 'synthetic-secret-value-12345'
REQUEST = {
    'request_id': 'request-1',
    'session_id': 'session-1',
    'turn_id': 'turn-1',
    'cwd': '/home/demo/sample',
    'command': 'make test',
    'time': '2026-12-16T12:00:00Z',
    'tool': 'Bash',
    'description': 'Run the tests',
}


@pytest.fixture
def fake() -> Iterator[FakeSystemOne]:
    service = FakeSystemOne()
    service.start()
    try:
        yield service
    finally:
        service.stop()


@pytest.fixture
def client(db: psycopg.Connection, test_schema: str, fake: FakeSystemOne) -> Iterator[TestClient]:
    cfg = Config(database_url=schema_url(test_schema), decision_url=fake.url, decision_model='synthetic-model')
    with TestClient(server.build_app(cfg, TOKEN)) as c:
        yield c


def post(client: TestClient, payload: dict[str, Any] = REQUEST) -> Any:
    return client.post('/approve', json=payload, headers=AUTH)


def counts(db: psycopg.Connection) -> tuple[int, int]:
    cases = db.execute('select count(*) from decision_cases').fetchone()
    predictions = db.execute('select count(*) from decision_predictions').fetchone()
    assert cases is not None and predictions is not None
    return cases[0], predictions[0]


def test_walkthrough(
    client: TestClient, db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    deliveries = []
    for _ in range(2):
        response = post(client)
        deliveries.append((response.status_code, response.text))
        assert response.status_code == 200 and response.json() == {}
    assert counts(db) == (1, 1)
    row = db.execute('select case_id, model, policy_id, route, latency_ms from decision_predictions').fetchone()
    assert row is not None
    case_id, model, policy_id, route, latency = row
    assert model == 'synthetic-model' and policy_id is not None and route == 'abstain' and latency is not None
    assert cli.main(['decisions', 'list', '--kind', 'approval', '--limit', '10', '--json']) == 0
    listing = capsys.readouterr().out
    assert str(case_id) in listing and 'approval' in listing
    json.loads(listing)
    assert cli.main(['decisions', 'show', str(case_id), '--json']) == 0
    shown = capsys.readouterr().out
    data = json.loads(shown)
    assert 'abstain' in shown and '0.9' in shown and 'synthetic-model' in shown
    assert 'question' in shown and 'policy' in shown and 'make test' in shown
    for status, body in deliveries:
        print('HTTP', status, body)
    print('one approval case', case_id, 'prediction', json.dumps(data), route)
    migrate(db, default_migrations_dir())
    migrate(db, default_migrations_dir())
    assert counts(db) == (1, 1)


def test_duplicate_conflict_and_second_request(client: TestClient, db: psycopg.Connection, fake: FakeSystemOne) -> None:
    assert post(client).json() == {}
    assert post(client).json() == {}
    conflict = post(client, {**REQUEST, 'command': 'make install'})
    assert conflict.status_code >= 400
    assert post(client, {**REQUEST, 'request_id': 'request-2'}).json() == {}
    assert counts(db) == (2, 2)
    assert len(fake.requests) == 2
    assert 'make install' not in str(db.execute('select row_to_json(c) from decision_cases c').fetchall())


def test_concurrent_redelivery(client: TestClient, db: psycopg.Connection, fake: FakeSystemOne) -> None:
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: post(client), range(2)))
    assert all(r.status_code == 200 and r.json() == {} for r in results)
    assert counts(db) == (1, 1)
    assert len(fake.requests) == 1


def test_disabled(db: psycopg.Connection, test_schema: str) -> None:
    with TestClient(server.build_app(Config(database_url=schema_url(test_schema)), TOKEN)) as c:
        assert post(c).status_code == 404


@pytest.mark.parametrize('headers', [{}, {'Authorization': 'Bearer wrong'}])
def test_authentication(client: TestClient, headers: dict[str, str]) -> None:
    assert client.post('/approve', json=REQUEST, headers=headers).status_code == 401
    assert client.post('/prime?tool=claude', json={'cwd': '/x'}, headers=headers).status_code == 401
    assert client.post('/mcp', json={}, headers=headers).status_code == 401


def test_spoofed_host(client: TestClient) -> None:
    assert post(client, {**REQUEST, 'host': 'another-host'}).status_code == 403


def test_malformed_json(client: TestClient) -> None:
    assert client.post('/approve', content=b'{', headers=AUTH).status_code == 400


def test_oversized(client: TestClient) -> None:
    assert client.post('/approve', content=b' ' * 65537, headers=AUTH).status_code == 413


def test_unsupported_tool(client: TestClient) -> None:
    assert post(client, {**REQUEST, 'tool': 'Python'}).status_code == 400


@pytest.mark.parametrize(
    'command',
    [
        f'curl -H "Authorization: Bearer {MARKER}" https://example.test',
        f'TOKEN={MARKER} make test',
        f'curl https://user:{MARKER}@example.test',
        'unfamiliar --flag example',
        'printf "first\\nsecond"\nmake\ttest',
    ],
)
def test_full_observation_is_kept(
    client: TestClient,
    db: psycopg.Connection,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    command: str,
) -> None:
    description = f'Synthetic description with {MARKER}\nand a tab\there'
    response = post(client, {**REQUEST, 'command': command, 'description': description})
    assert response.status_code == 200 and response.json() == {}
    event = db.execute('select snapshot from decision_events').fetchone()
    case = db.execute('select evidence from decision_cases').fetchone()
    assert event is not None and case is not None
    for snapshot in (event[0], case[0], fake.requests[0][2]['state']):
        assert snapshot['command'] == command and snapshot['description'] == description
        assert TOKEN not in json.dumps(snapshot)
    captured = capsys.readouterr()
    assert TOKEN not in response.text + captured.out + captured.err + caplog.text
    assert command not in response.text + captured.out + captured.err + caplog.text
    assert description not in response.text + captured.out + captured.err + caplog.text


def test_malformed_model_reply(client: TestClient, db: psycopg.Connection, fake: FakeSystemOne) -> None:
    fake.errors['POST'] = (200, b'not json')
    response = post(client)
    assert response.status_code == 200 and response.json() == {}
    assert counts(db) == (1, 1)
    row = db.execute('select route, error from decision_predictions').fetchone()
    assert row is not None and row[0] == 'abstain' and row[1]


def test_unknown_case(cli_env: CliEnv) -> None:
    assert cli.main(['decisions', 'show', '999999', '--json']) != 0


def test_model_timeout(client: TestClient, db: psycopg.Connection, fake: FakeSystemOne) -> None:
    fake.stall = True
    response = post(client)
    assert response.status_code == 200 and response.json() == {}
    assert counts(db) == (1, 1)
    row = db.execute('select route, error from decision_predictions').fetchone()
    assert row is not None and row[0] == 'abstain' and row[1]
