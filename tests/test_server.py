import asyncio
import json
import os
import stat
import subprocess
import threading
from collections.abc import Iterator, MutableMapping
from pathlib import Path
from typing import Any

import psycopg
import pytest
from starlette.testclient import TestClient

from brain_dongle import cli, prime, server
from brain_dongle.config import Config
from brain_dongle.db import connect
from tests.conftest import CliEnv, schema_url
from tests.test_lessons import mk_lesson

TOKEN = 'test-token'
AUTH = {'Authorization': f'Bearer {TOKEN}'}
REMOTE = 'git@github.com:acme/web.git'
CLAUDE_PAYLOAD = {
    'session_id': 'sess-1',
    'transcript_path': '/tmp/t.jsonl',
    'cwd': '/home/u/code/acme/web',
    'hook_event_name': 'SessionStart',
    'source': 'startup',
}
INIT = {
    'jsonrpc': '2.0',
    'id': 1,
    'method': 'initialize',
    'params': {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '1'}},
}
MCP_HEADERS = {**AUTH, 'Content-Type': 'application/json', 'Accept': 'application/json, text/event-stream'}
DEAD_URL = 'postgresql://localhost:1/x'


@pytest.fixture
def cfg(db: psycopg.Connection, test_schema: str) -> Config:
    return Config(database_url=schema_url(test_schema))


@pytest.fixture
def client(cfg: Config) -> Iterator[TestClient]:
    with TestClient(server.build_app(cfg, TOKEN)) as c:
        yield c


def serves(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute('select tool, via, source_session_id, host, cwd, repo from serves order by id').fetchall()


def lesson_count(db: psycopg.Connection) -> int:
    row = db.execute('select count(*) from serve_lessons').fetchone()
    assert row is not None
    return row[0]


def expected_text(db: psycopg.Connection, cwd: str, remote: str | None) -> str:
    where = prime.place(cwd, remote)
    return prime.text(where, prime.pick(db, where))


# auth


@pytest.mark.parametrize('headers', [{}, {'Authorization': 'Bearer nope'}, {'Authorization': TOKEN}])
@pytest.mark.parametrize('path', ['/prime?tool=claude', '/mcp'])
def test_missing_or_wrong_token_is_401(
    client: TestClient, db: psycopg.Connection, path: str, headers: dict[str, str]
) -> None:
    r = client.post(path, json=CLAUDE_PAYLOAD, headers=headers)
    assert r.status_code == 401
    assert r.text == 'unauthorized'
    assert serves(db) == []


def test_401_never_touches_the_database() -> None:
    with TestClient(server.build_app(Config(database_url=DEAD_URL), TOKEN)) as c:
        r = c.post('/prime?tool=claude', json=CLAUDE_PAYLOAD)
    assert (r.status_code, r.text) == (401, 'unauthorized')


def test_non_ascii_authorization_is_401(client: TestClient) -> None:
    r = client.post('/prime?tool=claude', content=b'{"cwd":"/x"}', headers={b'Authorization': b'Bearer caf\xe9'})
    assert r.status_code == 401


# /prime


def test_claude_reply_and_log(client: TestClient, db: psycopg.Connection) -> None:
    mk_lesson(db, 'Run the tests first.', scope=('repo', 'web'))
    mk_lesson(db, 'Keep replies short.')
    r = client.post(
        '/prime?tool=claude', json=CLAUDE_PAYLOAD, headers={**AUTH, 'X-Git-Remote': REMOTE, 'X-Host': 'box1'}
    )
    assert r.status_code == 200
    want = expected_text(db, CLAUDE_PAYLOAD['cwd'], REMOTE)
    assert 'Run the tests first.' in want
    assert r.json() == {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': want}}
    assert serves(db) == [('claude', 'prime', 'sess-1', 'box1', CLAUDE_PAYLOAD['cwd'], 'web')]
    assert lesson_count(db) == 2


def test_codex_has_the_same_shape(client: TestClient, db: psycopg.Connection) -> None:
    mk_lesson(db, 'Keep replies short.')
    r = client.post('/prime?tool=codex', json=CLAUDE_PAYLOAD, headers=AUTH)
    want = expected_text(db, CLAUDE_PAYLOAD['cwd'], None)
    assert r.json() == {'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': want}}
    assert [row[0] for row in serves(db)] == ['codex']


def test_pi_reply_is_text(client: TestClient, db: psycopg.Connection) -> None:
    mk_lesson(db, 'Keep replies short.')
    r = client.post('/prime?tool=pi', json={'cwd': '/home/u/code/acme/web'}, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {'text': expected_text(db, '/home/u/code/acme/web', None)}
    assert serves(db)[0][:3] == ('pi', 'prime', None)


def test_no_lessons_is_empty_object_and_still_logged(client: TestClient, db: psycopg.Connection) -> None:
    r = client.post('/prime?tool=claude', json=CLAUDE_PAYLOAD, headers=AUTH)
    assert r.status_code == 200
    assert r.json() == {}
    assert len(serves(db)) == 1
    assert lesson_count(db) == 0


def test_no_lessons_pi_is_empty_text(client: TestClient) -> None:
    r = client.post('/prime?tool=pi', json={'cwd': '/x'}, headers=AUTH)
    assert r.json() == {'text': ''}


def test_body_is_json_whatever_the_content_type(client: TestClient, db: psycopg.Connection) -> None:
    headers = {**AUTH, 'Content-Type': 'application/x-www-form-urlencoded'}
    r = client.post('/prime?tool=claude', content=b'{"cwd":"/x"}', headers=headers)
    assert r.status_code == 200
    assert len(serves(db)) == 1


@pytest.mark.parametrize(
    ('query', 'body'),
    [
        ('', b'{"cwd":"/x"}'),
        ('?tool=vim', b'{"cwd":"/x"}'),
        ('?tool=claude', b'[1]'),
        ('?tool=claude', b'not json'),
        ('?tool=claude', b'{}'),
        ('?tool=claude', b'{"cwd":""}'),
        ('?tool=claude', b'{"cwd":5}'),
        ('?tool=claude', b'{"cwd":"/x","session_id":7}'),
    ],
)
def test_bad_requests_are_400_and_write_nothing(
    client: TestClient, db: psycopg.Connection, query: str, body: bytes
) -> None:
    r = client.post(f'/prime{query}', content=body, headers=AUTH)
    assert r.status_code == 400
    assert '\n' not in r.text.strip()
    assert serves(db) == []


def test_database_down_is_503() -> None:
    with TestClient(server.build_app(Config(database_url=DEAD_URL), TOKEN)) as c:
        r = c.post('/prime?tool=claude', json=CLAUDE_PAYLOAD, headers=AUTH)
    assert (r.status_code, r.text) == (503, 'database unavailable')


# remote and cwd


def test_remote_header_decides_the_repo_not_the_cwd(client: TestClient, db: psycopg.Connection) -> None:
    mk_lesson(db, 'Web rule.', scope=('repo', 'web'))
    r = client.post(
        '/prime?tool=claude',
        json={'cwd': '/home/u/wt/agent-1', 'session_id': 's'},
        headers={**AUTH, 'X-Git-Remote': 'git@github.com:acme/web.git'},
    )
    text = r.json()['hookSpecificOutput']['additionalContext']
    assert 'Web rule.' in text
    assert 'lessons for web ' in text
    assert serves(db)[0][5] == 'web'
    assert lesson_count(db) == 1


@pytest.mark.parametrize('field', ['cwd', 'session_id'])
@pytest.mark.parametrize('value', ['a\x00b', '\ud800'])
def test_unstorable_text_is_400(client: TestClient, db: psycopg.Connection, field: str, value: str) -> None:
    body = {'cwd': '/x', 'session_id': 's', field: value}
    r = client.post('/prime?tool=claude', content=json.dumps(body), headers=AUTH)  # json.dumps escapes both
    assert r.status_code == 400
    assert serves(db) == []


def test_slow_database_is_503_and_logs_nothing(client: TestClient, db: psycopg.Connection, test_schema: str) -> None:
    with connect(schema_url(test_schema)) as holder:
        holder.execute('begin')
        holder.execute('lock table serves in access exclusive mode')
        # A safety release: if statement_timeout regresses, the request finishes and the asserts fail, not CI.
        release = threading.Timer(5, lambda: holder.execute('rollback'))
        release.start()
        try:
            r = client.post('/prime?tool=claude', json=CLAUDE_PAYLOAD, headers=AUTH)
        finally:
            release.cancel()
    assert (r.status_code, r.text) == (503, 'database unavailable')
    assert serves(db) == []


# the app itself


def test_repr_of_the_app_hides_the_token(cfg: Config) -> None:
    app = server.build_app(cfg, TOKEN)
    assert TOKEN not in repr(app.user_middleware)


def ws_scope(token: str | None) -> dict[str, Any]:
    headers = [(b'authorization', f'Bearer {token}'.encode())] if token else []
    return {'type': 'websocket', 'path': '/ws', 'headers': headers}


def drive_websocket(token: str | None) -> tuple[list[dict[str, Any]], list[str]]:
    """Run a websocket scope through BearerAuth around an inner app that accepts. Returns (sent, inner calls)."""
    calls: list[str] = []
    sent: list[dict[str, Any]] = []

    async def inner(scope: Any, receive: Any, send: Any) -> None:
        calls.append(scope['type'])
        await send({'type': 'websocket.accept'})

    async def receive() -> dict[str, Any]:
        return {'type': 'websocket.connect'}

    async def send(message: MutableMapping[str, Any]) -> None:
        sent.append(dict(message))

    asyncio.run(server.BearerAuth(inner, server.Secret(TOKEN))(ws_scope(token), receive, send))
    return sent, calls


def test_websocket_without_the_token_is_closed_1008() -> None:
    sent, calls = drive_websocket(None)
    assert sent == [{'type': 'websocket.close', 'code': 1008}]
    assert calls == []


def test_websocket_with_the_wrong_token_is_closed_1008() -> None:
    sent, calls = drive_websocket('nope')
    assert sent == [{'type': 'websocket.close', 'code': 1008}]
    assert calls == []


def test_websocket_with_the_token_is_accepted() -> None:
    sent, calls = drive_websocket(TOKEN)
    assert sent == [{'type': 'websocket.accept'}]
    assert calls == ['websocket']


# /mcp


@pytest.mark.parametrize('host', [None, 'brain-dongle:8765', 'localhost:8765'])
def test_mcp_initialize_answers_for_any_host(client: TestClient, host: str | None) -> None:
    headers = dict(MCP_HEADERS)
    if host:
        headers['Host'] = host
    r = client.post('/mcp', content=json.dumps(INIT), headers=headers)
    assert r.status_code == 200


# CLI


def write_serve_config(env: CliEnv, secrets_text: str | None) -> None:
    lines = [f'database_url = "{env.url}"']
    if secrets_text is not None:
        secrets = env.root / 'secrets.toml'
        secrets.write_text(secrets_text)
        lines.append(f'secrets_file = "{secrets}"')
    env.config.write_text('\n'.join(lines) + '\nserve_host = "0.0.0.0"\nserve_port = 9001\n')


def test_serve_without_token_exits_1(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    write_serve_config(cli_env, 'slack_bot_token = "xoxb-synthetic"\n')
    assert cli.main(['serve']) == 1
    captured = capsys.readouterr()
    assert captured.err == 'bdongle serve: no serve_token in secrets\n'
    assert 'xoxb-synthetic' not in captured.out + captured.err


def test_serve_runs_uvicorn_with_config_then_flags(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    import uvicorn

    write_serve_config(cli_env, f'serve_token = "{TOKEN}"\n')
    calls: list[dict[str, Any]] = []
    monkeypatch.setattr(uvicorn, 'run', lambda app, **kw: calls.append(kw))
    assert cli.main(['serve']) == 0
    assert (calls[0]['host'], calls[0]['port']) == ('0.0.0.0', 9001)
    assert 'listening on 0.0.0.0:9001' in capsys.readouterr().err
    assert cli.main(['serve', '--host', '127.0.0.1', '--port', '8799']) == 0
    assert (calls[1]['host'], calls[1]['port']) == ('127.0.0.1', 8799)
    assert TOKEN not in capsys.readouterr().err


# the Claude hook

HOOK = Path(__file__).parent.parent / 'hooks' / 'claude-session-start.sh'


STUB_CURL = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_DIR/argv"
prev=
for a in "$@"; do
  case "$prev" in
    -H) case "$a" in @*) cat "${a#@}" >> "$STUB_DIR/headers" ;; *) printf '%s\\n' "$a" >> "$STUB_DIR/headers" ;; esac ;;
    --data-binary) if [ "$a" = "@-" ]; then cat > "$STUB_DIR/stdin"; fi ;;
  esac
  prev=$a
done
echo '{"stub":true}'
exit "$STUB_EXIT"
"""


def stub_curl(tmp_path: Path, exit_code: int = 0) -> dict[str, str]:
    """A curl that records argv, every -H (reading `@file` ones now), and stdin only for `--data-binary @-`."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    stub = bin_dir / 'curl'
    stub.write_text(STUB_CURL)
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    return {
        **os.environ,
        'PATH': f'{bin_dir}:{os.environ["PATH"]}',
        'BDONGLE_TOKEN_FILE': str(tmp_path / 'token'),
        'STUB_DIR': str(tmp_path),
        'STUB_EXIT': str(exit_code),
    }


def run_hook(env: dict[str, str], body: str = '{"cwd":"/x"}') -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ['bash', str(HOOK)], input=body, capture_output=True, text=True, env=env, timeout=20, check=False
    )


def test_hook_posts_body_token_and_tool(tmp_path: Path) -> None:
    env = stub_curl(tmp_path)
    (tmp_path / 'token').write_text(TOKEN + '\n')
    done = run_hook(env, '{"session_id":"s","cwd":"/x"}')
    assert done.returncode == 0
    argv = (tmp_path / 'argv').read_text()
    assert TOKEN not in argv  # argv shows in `ps`
    assert f'Authorization: Bearer {TOKEN}' in (tmp_path / 'headers').read_text()
    assert '/prime?tool=claude' in argv
    assert (tmp_path / 'stdin').read_text() == '{"session_id":"s","cwd":"/x"}'
    assert done.stdout.strip() == '{"stub":true}'


def test_hook_reads_the_remote_of_the_project_dir(tmp_path: Path) -> None:
    env = stub_curl(tmp_path)
    (tmp_path / 'token').write_text(TOKEN)
    repo = tmp_path / 'proj'
    repo.mkdir()
    subprocess.run(['git', 'init', '-q'], cwd=repo, check=True)
    subprocess.run(['git', 'remote', 'add', 'origin', 'git@example.com:acme/web.git'], cwd=repo, check=True)
    assert run_hook({**env, 'CLAUDE_PROJECT_DIR': str(repo)}).returncode == 0
    assert 'X-Git-Remote: git@example.com:acme/web.git' in (tmp_path / 'headers').read_text()


def test_hook_exits_0_without_a_token_file(tmp_path: Path) -> None:
    env = stub_curl(tmp_path)
    assert run_hook(env).returncode == 0
    assert not (tmp_path / 'argv').exists()


def test_hook_exits_0_when_curl_fails(tmp_path: Path) -> None:
    env = stub_curl(tmp_path, exit_code=22)
    (tmp_path / 'token').write_text(TOKEN)
    assert run_hook(env).returncode == 0
