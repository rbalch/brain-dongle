"""Acceptance tests for the synthetic System One probe."""

import importlib
import json
import os
import socket
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from brain_dongle.cli import main
from tests.fakesystemone import FakeSystemOne, answers_for

PROBE = ['probe', '--fixture', 'approval', '--show-request']
MARKER = 'SYNTHETIC-PRIVATE-MARKER'


@pytest.fixture
def fake() -> Iterator[FakeSystemOne]:
    service = FakeSystemOne()
    service.start()
    try:
        yield service
    finally:
        service.stop()


def config_at(tmp_path: Path, url: str) -> Path:
    config = tmp_path / 'config.toml'
    config.write_text(f'decision_url = "{url}"\ndecision_model = "synthetic-model"\n')
    return config


@pytest.fixture
def configured(fake: FakeSystemOne, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('BDONGLE_CONFIG', str(config_at(tmp_path, fake.url)))


def test_walkthrough(fake: FakeSystemOne, tmp_path: Path) -> None:
    env = dict(os.environ, BDONGLE_CONFIG=str(config_at(tmp_path, fake.url)))
    for args in (['health'], PROBE):
        result = subprocess.run(
            ['bdongle', 'decisions', *args], env=env, capture_output=True, text=True, check=False, timeout=10
        )
        print(result.stdout, end='')
        assert result.returncode == 0, result.stderr
        required = (
            (fake.url, 'synthetic-model', '32,767', '256', '512', 'ms', 'ok')
            if args[0] == 'health'
            else ('synthetic-model', '0.9', 'inspect', '1.5')
        )
        assert all(value in result.stdout for value in required)
    assert [(method, path) for method, path, _ in fake.requests] == [
        ('GET', '/health'),
        ('POST', '/v1/systemone'),
        ('POST', '/v1/systemone'),
    ]
    body = fake.requests[-1][2]
    assert body == fake.requests[1][2]
    assert set(body) == {'model', 'state', 'questions'}
    assert body['model'] == 'synthetic-model'
    assert 'git status' in json.dumps(body)
    assert {name: q['type'] for name, q in body['questions'].items()} == {
        'read': 'noul',
        'action': 'choice',
        'score': 'score',
    }
    print('/v1/systemone', json.dumps(body))


@pytest.mark.parametrize('args', [PROBE, ['health']], ids=['probe', 'health'])
def test_rejects_other_model(
    configured: None, fake: FakeSystemOne, capsys: pytest.CaptureFixture[str], args: list[str]
) -> None:
    fake.reply = lambda body: dict(answers_for(body), model=MARKER)
    assert main(['decisions', *args]) != 0
    output = capsys.readouterr()
    assert 'model' in output.err
    assert MARKER not in output.out + output.err


@pytest.mark.parametrize(
    ('name', 'change'),
    [
        ('read', None),
        ('read', {'type': 'choice'}),
        ('read', {'probabilities': {'yes': 1}}),
        ('read', {'probabilities': {'yes': 0.9, 'no': 0.1, 'extra': 0}}),
        ('score', {'legend': {'0': '0', '1': '2', '2': '1'}}),
        ('action', {'choice': MARKER}),
        ('action', {'choice': 'run'}),
        ('read', {'probabilities': {'yes': float('nan'), 'no': 0.1}}),
        ('read', {'probabilities': {'yes': 1.1, 'no': -0.1}}),
        ('read', {'probabilities': {'yes': 0.9, 'no': 0.5}}),
        ('score', {'score': 2}),
        ('read', {'noul': 0.1}),
    ],
    ids=[
        'missing',
        'wrong-type',
        'missing-option',
        'extra-option',
        'swapped-legend',
        'invalid-winner',
        'losing-choice',
        'nonfinite',
        'out-of-range',
        'wrong-total',
        'inconsistent-score',
        'inconsistent-noul',
    ],
)
def test_rejects_invalid_answer(
    configured: None,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
    name: str,
    change: dict[str, Any] | None,
) -> None:
    def reply(body: dict[str, Any]) -> dict[str, Any]:
        response = answers_for(body)
        if change is None:
            del response['answers'][name]
        else:
            response['answers'][name].update(change)
        return response

    fake.reply = reply
    assert main(['decisions', *PROBE]) != 0
    output = capsys.readouterr()
    assert 'answer' in output.err
    assert MARKER not in output.out + output.err


def test_noul_exposes_yes_when_no_wins(
    configured: None, fake: FakeSystemOne, capsys: pytest.CaptureFixture[str]
) -> None:
    def reply(body: dict[str, Any]) -> dict[str, Any]:
        response = answers_for(body)
        response['answers']['read'].update(noul=0.01, probabilities={'no': 0.99, 'yes': 0.01})
        return response

    fake.reply = reply
    assert main(['decisions', *PROBE]) == 0
    output = capsys.readouterr()
    assert 'P(yes)=0.01' in output.out


@pytest.mark.parametrize(
    ('field', 'count', 'allowed'),
    [
        ('questions', 512, True),
        ('questions', 513, False),
        ('options', 256, True),
        ('options', 257, False),
    ],
)
def test_deployed_limits(fake: FakeSystemOne, field: str, count: int, allowed: bool) -> None:
    api = importlib.import_module('brain_dongle.systemone')
    client = api.SystemOneClient(fake.url, 'synthetic-model')
    questions = (
        {str(i): {'type': 'noul'} for i in range(count)}
        if field == 'questions'
        else {'choice': {'type': 'choice', 'criteria': {str(i): None for i in range(count)}}}
    )
    if allowed:
        assert client.ask('synthetic', questions)
        assert fake.requests[0][2]['questions'] == questions
    else:
        with pytest.raises(ValueError, match=field):
            client.ask('synthetic', questions)
        assert fake.requests == []


@pytest.mark.parametrize(
    ('method', 'status', 'body'),
    [
        ('POST', 400, json.dumps({'error': {'message': MARKER}}).encode()),
        ('POST', 413, MARKER.encode()),
        ('POST', 502, MARKER.encode()),
        ('GET', 503, MARKER.encode()),
    ],
)
def test_http_errors(
    configured: None,
    fake: FakeSystemOne,
    capsys: pytest.CaptureFixture[str],
    method: str,
    status: int,
    body: bytes,
) -> None:
    fake.errors[method] = (status, body)
    args = PROBE if method == 'POST' else ['health']
    assert main(['decisions', *args]) != 0
    output = capsys.readouterr()
    assert f'HTTP {status}' in output.err
    assert MARKER not in output.out + output.err
    if method == 'GET':
        assert [request[0] for request in fake.requests] == ['GET']


def test_long_state_is_sent_intact(fake: FakeSystemOne) -> None:
    api = importlib.import_module('brain_dongle.systemone')
    client = api.SystemOneClient(fake.url, 'synthetic-model')
    fake.errors['POST'] = (413, MARKER.encode())
    state = 'synthetic ' * 40_000 + MARKER
    with pytest.raises(api.SystemOneError, match='HTTP 413') as raised:
        client.ask(state, {'read': {'type': 'noul'}})
    assert fake.requests[0][2]['state'] == state
    assert MARKER not in str(raised.value)


def test_stalled_server(
    configured: None, fake: FakeSystemOne, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cli = importlib.import_module('brain_dongle.commands.decisions')
    monkeypatch.setattr(cli, 'REQUEST_TIMEOUT', 0.1)
    fake.stall = True
    start = time.monotonic()
    assert main(['decisions', *PROBE]) != 0
    assert time.monotonic() - start < 2
    output = capsys.readouterr()
    assert 'timed out' in output.err
    assert MARKER not in output.out + output.err


def test_refused_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with socket.socket() as closed:
        closed.bind(('127.0.0.1', 0))
        url = f'http://127.0.0.1:{closed.getsockname()[1]}'
        monkeypatch.setenv('BDONGLE_CONFIG', str(config_at(tmp_path, url)))
        assert main(['decisions', *PROBE]) != 0
    output = capsys.readouterr()
    assert 'connection' in output.err
    assert MARKER not in output.out + output.err
