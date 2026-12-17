"""Further checks for observation privacy and inspection."""

import json

import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, server
from brain_dongle.config import Config
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_observations import AUTH, MARKER, REQUEST, post

pytest_plugins = ('tests.test_cr_observations',)


def test_list_and_show_have_prediction(client: TestClient, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    assert post(client).status_code == 200
    assert cli.main(['decisions', 'list', '--kind', 'approval', '--json']) == 0
    rows = json.loads(capsys.readouterr().out)
    assert len(rows) == 1
    assert cli.main(['decisions', 'show', str(rows[0]['id']), '--json']) == 0
    shown = json.loads(capsys.readouterr().out)
    for row in (rows[0], shown):
        assert row['route'] == 'abstain'
        assert row['model'] == 'synthetic-model'
        assert row['questions'] and row['probabilities'] and row['evidence'] and row['policy_version']


def test_database_failure_is_unavailable(fake: FakeSystemOne) -> None:
    cfg = Config(database_url='postgresql://localhost:1/x', decision_url=fake.url, decision_model='synthetic-model')
    with TestClient(server.build_app(cfg, 'synthetic-serve-token')) as client:
        response = client.post('/approve', json=REQUEST, headers=AUTH)
    assert response.status_code == 503
    assert not fake.requests


def test_request_id_is_not_stored_raw(client: TestClient, db: object) -> None:
    import psycopg

    assert isinstance(db, psycopg.Connection)
    assert post(client, {**REQUEST, 'request_id': MARKER}).json() == {}
    for table in ('decision_events', 'decision_cases', 'decision_predictions'):
        rows = db.execute(f'select row_to_json(t) from {table} t').fetchall()
        assert MARKER not in str(rows)


@pytest.mark.parametrize(
    'field,value',
    [
        ('time', 'tomorrow'),
        ('time', '2026-12-16T12:00:00'),
        ('cwd', 'relative'),
        ('cwd', '/tmp/../other'),
        ('cwd', ' '),
        ('command', '   '),
        ('session_id', '\n'),
    ],
)
def test_invalid_context_is_rejected(client: TestClient, field: str, value: str) -> None:
    assert post(client, {**REQUEST, field: value}).status_code == 400


def test_scope_action_and_time_are_recorded(client: TestClient, db: object) -> None:
    import psycopg

    assert isinstance(db, psycopg.Connection)
    assert post(client).json() == {}
    row = db.execute(
        'select e.host, e.snapshot, c.evidence, p.questions, p.probabilities, p.route '
        'from decision_events e join decision_cases c on c.event_id=e.id '
        'join decision_predictions p on p.case_id=c.id'
    ).fetchone()
    assert row is not None
    host, snapshot, evidence, questions, probabilities, route = row
    assert host == 'demo' and snapshot == evidence
    for field in ('cwd', 'command', 'time', 'tool', 'session_id', 'turn_id', 'description'):
        assert snapshot[field] == REQUEST[field]
    assert questions and probabilities and route == 'abstain'


@pytest.mark.parametrize(
    'command', ['git diff --stat', 'uv run pytest tests/test_config.py', 'git "status"', 'gh pr view 42']
)
def test_other_literal_commands_are_observed(client: TestClient, fake: FakeSystemOne, command: str) -> None:
    response = post(client, {**REQUEST, 'request_id': 'a' * 64, 'command': command})
    assert response.status_code == 200 and response.json() == {}
    assert len(fake.requests) == 1
    assert command in str(fake.requests)
