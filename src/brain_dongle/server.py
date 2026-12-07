"""The braindongle HTTP app: `/prime` for session hooks, and the MCP endpoint, behind one bearer token."""

import hmac
import json
from dataclasses import dataclass, field
from typing import Any

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from brain_dongle import db, prime
from brain_dongle.config import Config

TOOLS = ('claude', 'codex', 'pi')
BEARER = b'Bearer '
DB_TIMEOUT_S = 2  # the hook gives up at 3 s; a slower serve would be logged for nobody


class _BadRequest(Exception):
    pass


def _prime_blocking(
    cfg: Config, tool: str, cwd: str, session_id: str | None, remote: str | None, host: str | None
) -> str:
    where = prime.place(cwd, remote)
    with db.connect(cfg.database_url, connect_timeout=DB_TIMEOUT_S) as conn:
        conn.execute(f'set statement_timeout = {DB_TIMEOUT_S * 1000}')
        served = prime.pick(conn, where)
        prime.log(conn, tool=tool, via='prime', where=where, served=served, session_id=session_id, host=host)
    return prime.text(where, served)


def _storable(value: str) -> bool:
    """False for a NUL or a lone surrogate: valid JSON, but Postgres text cannot hold either."""
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return '\x00' not in value


async def _parse(request: Request) -> tuple[str, str, str | None]:
    tool = request.query_params.get('tool')
    if tool not in TOOLS:
        raise _BadRequest('tool must be claude, codex or pi')
    try:
        body: Any = json.loads(await request.body())
    except ValueError:  # includes UnicodeDecodeError and JSONDecodeError
        raise _BadRequest('body must be a JSON object') from None
    if not isinstance(body, dict):
        raise _BadRequest('body must be a JSON object')
    cwd = body.get('cwd')
    if type(cwd) is not str or not cwd:
        raise _BadRequest('cwd must be a non-empty string')
    session_id = body.get('session_id')
    if session_id is not None and type(session_id) is not str:
        raise _BadRequest('session_id must be a string')
    for name, value in (('cwd', cwd), ('session_id', session_id)):
        if value is not None and not _storable(value):
            raise _BadRequest(f'{name} holds a character the database cannot store')
    return tool, cwd, session_id


def _prime_route(cfg: Config) -> Any:
    async def handler(request: Request) -> Response:
        try:
            tool, cwd, session_id = await _parse(request)
        except _BadRequest as exc:
            return PlainTextResponse(str(exc), status_code=400)
        remote = request.headers.get('x-git-remote') or None
        host = request.headers.get('x-host') or None
        try:
            text = await run_in_threadpool(_prime_blocking, cfg, tool, cwd, session_id, remote, host)
        except psycopg.Error:
            return PlainTextResponse('database unavailable', status_code=503)
        if tool == 'pi':
            return JSONResponse({'text': text})
        if not text:
            return JSONResponse({})
        return JSONResponse({'hookSpecificOutput': {'hookEventName': 'SessionStart', 'additionalContext': text}})

    return handler


@dataclass(frozen=True)
class Secret:
    """Holds the token so no repr of the app (middleware kwargs included) can print it."""

    value: str = field(repr=False)


class BearerAuth:
    """Pure ASGI middleware: every request but lifespan needs the bearer token, and nothing behind it runs without it."""

    def __init__(self, app: ASGIApp, token: Secret) -> None:
        self.app = app
        self.token = token

    def _allowed(self, scope: Scope) -> bool:
        for name, value in scope.get('headers', []):
            if name.lower() == b'authorization':
                # Compare bytes: a non-ASCII header is a mismatch, never an error.
                return value.startswith(BEARER) and hmac.compare_digest(value[len(BEARER) :], self.token.value.encode())
        return False

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'lifespan' or self._allowed(scope):
            await self.app(scope, receive, send)
        elif scope['type'] == 'http':
            await PlainTextResponse('unauthorized', status_code=401)(scope, receive, send)
        elif scope['type'] == 'websocket':
            await send({'type': 'websocket.close', 'code': 1008})
        # any other scope type is refused by returning without calling the app


def build_app(cfg: Config, token: str) -> Starlette:
    mcp = MCPServer('braindongle')
    mcp.custom_route('/prime', methods=['POST'])(_prime_route(cfg))
    # The token is the guard, so the DNS-rebinding Host check is off: clients use brain-dongle:8765 over the tailnet.
    app = mcp.streamable_http_app(transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    app.add_middleware(BearerAuth, token=Secret(token))
    return app
