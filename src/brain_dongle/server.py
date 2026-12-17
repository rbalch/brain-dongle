"""The braindongle HTTP app: `/prime` for session hooks, and the MCP endpoint, behind one bearer token."""

import hashlib
import hmac
import json
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath
from time import monotonic
from typing import Any

import psycopg
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from brain_dongle import approval_gate, approval_hosts, approval_rules, clicks, db, decisions, embed, mcptools, prime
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
        if (
            scope['type'] == 'lifespan'
            or (scope['type'] == 'http' and scope['path'] in ('/approve', clicks.ROUTE) and scope['method'] == 'POST')
            or self._allowed(scope)
        ):
            await self.app(scope, receive, send)
        elif scope['type'] == 'http':
            await PlainTextResponse('unauthorized', status_code=401)(scope, receive, send)
        elif scope['type'] == 'websocket':
            await send({'type': 'websocket.close', 'code': 1008})
        # any other scope type is refused by returning without calling the app


def build_mcp(cfg: Config) -> MCPServer:
    """The MCP server with its three tools; each call opens its own database connection."""
    mcp = MCPServer('braindongle')

    @mcp.tool(
        description=(
            "Ryan's live lessons for this working directory. Call at the start of a task, or when unsure how Ryan"
            ' wants something done. Pass your working directory as cwd, and the git remote URL if you know it.'
            " language (for example python) adds that language's lessons."
        )
    )
    def lessons(cwd: str, git_remote: str | None = None, language: str | None = None, limit: int = 25) -> str:
        with db.connect(cfg.database_url) as conn:
            return mcptools.lessons_for(conn, cwd=cwd, remote=git_remote, language=language, limit=limit, tool='mcp')

    @mcp.tool(
        description=(
            "Search Ryan's past agent sessions (episodes) for this codebase. Pass your working directory as cwd and"
            ' the git remote URL as git_remote. Set wide=true only when you have a clear reason to look at other'
            ' codebases; results from other codebases are marked, may belong to a different client, and are context'
            ' only: never copy their code, names or decisions into this codebase, and be cautious about lessons'
            ' drawn from them. since is YYYY-MM-DD; project is a substring of the project path; corrected keeps'
            ' only episodes where Ryan corrected the agent.'
        )
    )
    def search(
        query: str,
        cwd: str | None = None,
        git_remote: str | None = None,
        wide: bool = False,
        project: str | None = None,
        since: str | None = None,
        corrected: bool = False,
        limit: int = 10,
    ) -> str:
        embedder = None
        if cfg.embed_url and cfg.embed_model:
            embedder = embed.Embedder(cfg.embed_url, cfg.embed_model, timeout=10)
        with db.connect(cfg.database_url) as conn:
            return mcptools.search_episodes(
                conn,
                embedder,
                cfg.embed_model,
                query=query,
                cwd=cwd,
                remote=git_remote,
                wide=wide,
                project=project,
                since=since,
                corrected=corrected,
                limit=limit,
            )

    @mcp.tool(
        description=(
            'Save something Ryan asked you to remember, in his words. Pass your working directory as cwd and the git'
            ' remote URL as git_remote when you know it.'
            ' Set scope only when he said where it applies (everywhere -> global, this repo -> repo).'
            ' braindongle files it as a candidate lesson tonight.'
        )
    )
    def remember(text: str, cwd: str | None = None, git_remote: str | None = None, scope: str | None = None) -> str:
        with db.connect(cfg.database_url) as conn:
            return mcptools.remember(conn, text=text, cwd=cwd, remote=git_remote, scope=scope, tool='mcp')

    return mcp


def _approval_host(cfg: Config, token: str) -> str | None:
    with db.connect(cfg.database_url, connect_timeout=DB_TIMEOUT_S) as conn:
        conn.execute(f'set statement_timeout = {DB_TIMEOUT_S * 1000}')
        return approval_hosts.authenticate(conn, token)


def _record_click(cfg: Config, host: str, token: str, event: dict[str, Any], source_proven: bool) -> bool:
    with db.connect(cfg.database_url, connect_timeout=DB_TIMEOUT_S) as conn:
        conn.execute(f'set statement_timeout = {DB_TIMEOUT_S * 1000}')
        return clicks.authenticated_record(conn, host, token, event, source_proven=source_proven)


def _approve_route(cfg: Config, master_token: Secret, *, evidence: bool = False) -> Any:
    async def handler(request: Request) -> Response:
        received_at = monotonic()
        available = cfg.approval_click_evidence if evidence else bool(cfg.decision_url and cfg.decision_model)
        if not cfg.approvals_enabled or not available:
            return PlainTextResponse('not found', status_code=404)
        peer = request.client
        if request.scope['scheme'] == 'https':
            transport = 'https'
        elif peer is not None and approval_hosts.loopback(peer.host):
            transport = 'loopback'
        else:
            return PlainTextResponse('untrusted transport', status_code=403)
        authorization = request.headers.getlist('authorization')
        if len(authorization) != 1 or not authorization[0].startswith('Bearer '):
            return PlainTextResponse('unauthorized', status_code=401)
        token = authorization[0][len('Bearer ') :]
        if not approval_hosts.TOKEN.fullmatch(token) or hmac.compare_digest(
            token.encode(), master_token.value.encode()
        ):
            return PlainTextResponse('unauthorized', status_code=401)
        try:
            host = await run_in_threadpool(_approval_host, cfg, token)
        except psycopg.Error:
            if cfg.approvals_live_enabled and not evidence:
                return JSONResponse({})
            return PlainTextResponse('database unavailable', status_code=503)
        if host is None:
            return PlainTextResponse('unauthorized', status_code=401)
        body = bytearray()
        async for chunk in request.stream():
            body.extend(chunk)
            if len(body) > 65536:
                return PlainTextResponse('too large', status_code=413)
        try:
            payload = json.loads(body.decode('utf-8'))
        except (ValueError, RecursionError):
            return PlainTextResponse('invalid request', status_code=400)
        if not isinstance(payload, dict):
            return PlainTextResponse('invalid request', status_code=400)
        if (evidence or 'host' in payload) and payload.get('host') != host:
            return PlainTextResponse('forbidden', status_code=403)
        if evidence:
            payload.pop('host')
            event = clicks.parse(payload)
            if (
                event is None
                or event['kind'] == 'permission_request'
                or any(
                    isinstance(value, str)
                    and (not _storable(value) or token in value or (master_token.value and master_token.value in value))
                    for value in event.values()
                )
            ):
                return PlainTextResponse('invalid evidence', status_code=400)
            try:
                recorded = await run_in_threadpool(
                    _record_click, cfg, host, token, event, approval_hosts.proven_click(event)
                )
            except psycopg.Error:
                return PlainTextResponse('database unavailable', status_code=503)
            return JSONResponse({}) if recorded else PlainTextResponse('unauthorized', status_code=401)
        required = ('request_id', 'session_id', 'turn_id', 'cwd', 'command', 'time', 'tool')
        project_fields = {'project', 'git_common_dir', 'git_remote'}
        allowed = {*required, 'description', 'host', 'codex_version', 'reviewer', *project_fields}
        if (
            set(payload) - allowed
            or any(type(payload.get(k)) is not str or not payload[k] for k in required)
            or payload['tool'] != 'Bash'
            or any(type(v) is not str or not _storable(v) for v in payload.values())
            or any(token in v or (master_token.value and master_token.value in v) for v in payload.values())
            or (bool(project_fields & payload.keys()) and approval_hosts.project_from_fields(payload) is None)
            or ('codex_version' in payload and not approval_hosts.CODEX_VERSION.fullmatch(payload['codex_version']))
        ):
            return PlainTextResponse('invalid request', status_code=400)
        try:
            when = datetime.fromisoformat(payload['time'])
            cwd = PurePosixPath(payload['cwd'])
            if when.tzinfo is None or not cwd.is_absolute() or '..' in cwd.parts:
                raise ValueError
            if any(not payload[k].strip() for k in required) or any(
                any(ord(c) < 32 for c in v) for k, v in payload.items() if k not in ('command', 'description')
            ):
                raise ValueError
        except (ValueError, OverflowError):
            return PlainTextResponse('invalid request', status_code=400)
        if cfg.approval_click_evidence and 'codex_version' in payload:
            proven = approval_gate.proven({**payload, 'transport': transport})
            evidence_fields = {key: payload[key] for key in (*clicks.SCOPE, 'time') if key in payload}
            event = {
                **evidence_fields,
                'kind': 'permission_request',
                'event_id': hashlib.sha256(payload['request_id'].encode()).hexdigest(),
                'version': payload['codex_version'],
            }
            if proven:
                event['permission_class'] = approval_rules.LOCAL_BASH
            try:
                await run_in_threadpool(_record_click, cfg, host, token, event, proven)
            except psycopg.Error:
                # An evidence write failure must not prevent the private observation.
                pass
        try:
            route = await run_in_threadpool(decisions.observe, cfg, payload, host, token, transport, received_at)
        except psycopg.Error:
            if cfg.approvals_live_enabled:
                return JSONResponse({})
            return PlainTextResponse('database unavailable', status_code=503)
        if route == 'unauthorized':
            return PlainTextResponse('unauthorized', status_code=401)
        if route == 'conflict':
            return PlainTextResponse('conflicting request', status_code=409)
        return JSONResponse(approval_gate.ALLOW if route == 'allow' else {})

    return handler


def build_app(cfg: Config, token: str) -> Starlette:
    mcp = build_mcp(cfg)
    mcp.custom_route('/prime', methods=['POST'])(_prime_route(cfg))
    secret = Secret(token)
    mcp.custom_route('/approve', methods=['POST'])(_approve_route(cfg, secret))
    mcp.custom_route(clicks.ROUTE, methods=['POST'])(_approve_route(cfg, secret, evidence=True))
    # The token is the guard, so the DNS-rebinding Host check is off: clients use brain-dongle:8765 over the tailnet.
    app = mcp.streamable_http_app(transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
    app.add_middleware(BearerAuth, token=secret)
    return app
