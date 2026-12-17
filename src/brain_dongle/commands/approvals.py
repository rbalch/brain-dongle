"""Enroll personal Codex hosts and inspect their approval observation setup."""

import argparse
import asyncio
import json
import os
import secrets
import shlex
import shutil
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx2
import psycopg

from brain_dongle import approval_hosts as hosts
from brain_dongle import config, db


def _enroll(conn: psycopg.Connection, host: str, path: Path) -> None:
    token = secrets.token_urlsafe(32)
    written = False
    try:
        with conn.transaction():
            conn.execute(
                'insert into approval_hosts (host, credential_hash) values (%s, %s)', (host, hosts.digest(token))
            )
            hosts.write_credential(path, token)
            written = True
    except (OSError, psycopg.Error):
        if written:
            path.unlink()
        raise
    print(f'Enrolled {host}. Transfer the private credential file at {str(path)!r} over authenticated SSH.')
    print('Keep mode 0600 on the enrolled host. Run approvals setup there.')


def _setup(host: str, path: Path, url: str) -> None:
    if not hosts.trusted_origin(url):
        raise ValueError('transport must use HTTPS or a numeric loopback address')
    if not path.is_absolute():
        raise ValueError('credential file must use an absolute path')
    exe = shutil.which('bdongle')
    command = [str(Path(exe).absolute())] if exe else [sys.executable, '-m', 'brain_dongle.cli']
    flags = [f'BDONGLE_APPROVAL_HOST={host}', f'BDONGLE_APPROVAL_TOKEN_FILE={path}', f'BDONGLE_APPROVAL_URL={url}']
    hook = {
        'matcher': 'Bash',
        'hooks': [
            {'type': 'command', 'command': shlex.join(['env', *flags, *command, 'approvals', 'hook']), 'timeout': 3}
        ],
    }
    print(f'On the enrolled host {host}, merge these entries into your user-level ~/.codex/hooks.json.')
    print(json.dumps({'hooks': {'PreToolUse': [hook], 'PermissionRequest': [hook]}}, indent=2))
    print('Set approvals_reviewer = "user" in ~/.codex/config.toml where policy permits.')
    print('Use /hooks in Codex to review and trust these entries. Check the actual fallback in a synthetic prompt.')
    _cleanup(host, path)


def _cleanup(host: str, path: Path) -> None:
    print(f'To clean up {host}, remove the two bdongle approval hook entries from ~/.codex/hooks.json.')
    print(f'Remove the host credential at {str(path)!r} on the enrolled host and any transfer copies.')


def _doctor(conn: psycopg.Connection, host: str, url: str, reviewer: str | None) -> int:
    enrolled = conn.execute('select 1 from approval_hosts where host = %s', (host,)).fetchone() is not None
    record = hosts.latest(conn, host)
    version = record.get('codex_version')
    transport = record.get('transport')
    project = hosts.project_from_fields(record)
    mode = hosts.project_mode(conn, host, project)
    print(f'Host {host}: {"enrolled" if enrolled else "missing or revoked"}')
    print(f'Codex version at last authenticated observation: {version or "missing"}')
    print(f'Last authenticated transport: {transport or "missing"}')
    trusted_transport = hosts.trusted_origin(url) and transport in ('https', 'loopback')
    print(f'Transport readiness: {"verified" if trusted_transport else "unavailable"}')
    print(f'Project trust: {mode or "unverified"}')
    print(f'Reviewer evidence: {reviewer or "missing"} (operator report of actual fallback)')
    ready = enrolled and bool(version) and trusted_transport and mode == 'observe' and reviewer == 'user'
    print(f'Observation readiness: {"ready" if ready else "unavailable"}')
    print('Click matching and live mode unavailable.')
    return 0 if ready else 1


def _trust_or_observe(conn: psycopg.Connection, args: argparse.Namespace) -> int:
    host, path = args.host, args.project
    if not hosts.canonical_path(path):
        raise ValueError('project must be a canonical absolute path on the enrolled host')
    project = hosts.project_from_fields(hosts.latest(conn, host, path))
    if project is None:
        raise ValueError('no unambiguous project identity from this host; first send a synthetic permission request')
    verb = 'Trust' if args.action == 'trust' else 'Set observe mode for'
    print(f'{verb} {host} project {path!r}, Git common directory {project.common_dir!r}, remote {project.remote!r}.')
    if args.action == 'trust':
        print('Changed project scripts may run with approved command privileges if live mode is enabled later.')
    if not _confirmed():
        return 1
    with conn.transaction():
        if hosts.project_from_fields(hosts.latest(conn, host, path)) != project:
            raise ValueError('host project evidence changed; review the new scope')
        if args.action == 'trust':
            conn.execute(
                'insert into approval_projects (host, common_dir, remote) values (%s, %s, %s) '
                'on conflict (host, common_dir) do update set remote=excluded.remote, observe=false '
                'where approval_projects.remote <> excluded.remote',
                (host, project.common_dir, project.remote),
            )
        else:
            changed = conn.execute(
                'update approval_projects set observe=true where host=%s and common_dir=%s and remote=%s',
                (host, project.common_dir, project.remote),
            )
            if changed.rowcount != 1:
                raise ValueError('trust this exact project before setting observe mode')
    return 0


def _confirmed() -> bool:
    try:
        confirmed = input('Type yes to confirm: ').strip() == 'yes'
    except EOFError:
        confirmed = False
    if not confirmed:
        print('Change cancelled.', file=sys.stderr)
    return confirmed


def _operator(args: argparse.Namespace) -> int:
    if not hosts.HOST.fullmatch(args.host):
        print('bdongle approvals: invalid host name', file=sys.stderr)
        return 1
    path = args.credential_file or hosts.credential_path(args.host)
    try:
        if args.action == 'setup':
            _setup(args.host, path, args.url)
            return 0
        cfg = config.load()
        with db.connect(cfg.database_url, connect_timeout=2) as conn:
            if args.action == 'doctor':
                return _doctor(conn, args.host, args.url, args.reviewer)
            if args.action in ('trust', 'mode'):
                return _trust_or_observe(conn, args)
            if args.action == 'enroll':
                if not path.is_absolute():
                    raise ValueError('credential file must use an absolute path')
                print(f'Enroll personal host {args.host} and write a private credential to {str(path)!r}.')
                if not _confirmed():
                    return 1
                _enroll(conn, args.host, path)
            else:
                print(f'Revoke {args.host} and remove its project trust.')
                if not _confirmed():
                    return 1
                conn.execute('delete from approval_hosts where host = %s', (args.host,))
                _cleanup(args.host, path)
    except psycopg.errors.UniqueViolation:
        print('bdongle approvals: host already enrolled; remove it before issuing a new credential', file=sys.stderr)
        return 1
    except (OSError, psycopg.Error, TypeError):
        print('bdongle approvals: could not access the private file or database', file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f'bdongle approvals: {exc}', file=sys.stderr)
        return 1
    return 0


def _installed_version() -> str | None:
    try:
        version = subprocess.check_output(
            ['codex', '--version'],
            cwd=Path.home(),
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.35,
        ).strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return version if hosts.CODEX_VERSION.fullmatch(version) else None


async def _deliver(url: str, token: str, payload: dict[str, str]) -> None:
    headers = {'Authorization': f'Bearer {token}'}
    async with httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client:
        for _ in range(2):
            try:
                async with asyncio.timeout(0.8), client.stream('POST', url, headers=headers, json=payload) as response:
                    if response.status_code not in (502, 503, 504):
                        return
            except (TimeoutError, httpx2.TransportError):
                continue


def _hook(_: argparse.Namespace) -> int:
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            return 0
        event = json.loads(raw)
        if not isinstance(event, dict) or event.get('tool_name') != 'Bash':
            return 0
        # PreToolUse does not prove an approval happened. CR-04 adds call matching.
        if event.get('hook_event_name') != 'PermissionRequest':
            return 0
        host = os.environ['BDONGLE_APPROVAL_HOST']
        url = os.environ.get('BDONGLE_APPROVAL_URL', hosts.DEFAULT_URL)
        if not hosts.HOST.fullmatch(host) or not hosts.trusted_origin(url):
            return 0
        action = event.get('tool_input')
        if not isinstance(action, dict):
            return 0
        payload = {
            'host': host,
            'request_id': str(uuid4()),
            'session_id': event.get('session_id'),
            'turn_id': event.get('turn_id'),
            'cwd': event.get('cwd'),
            'command': action.get('command'),
            'time': datetime.now(UTC).isoformat(),
            'tool': 'Bash',
        }
        if any(type(value) is not str or not value.strip() for value in payload.values()):
            return 0
        if not hosts.canonical_path(payload['cwd']):
            return 0
        description = action.get('description')
        if description is not None:
            if not isinstance(description, str):
                return 0
            payload['description'] = description
        token_file = Path(os.environ.get('BDONGLE_APPROVAL_TOKEN_FILE') or hosts.credential_path(host))
        if not token_file.is_absolute():
            return 0
        token = hosts.read_credential(token_file)
        # The pinned local Bash hook reports the execution cwd as its top-level cwd.
        version = _installed_version()
        project = hosts.discover_project(payload['cwd'])
        if project:
            payload.update(project.fields())
        if version:
            payload['codex_version'] = version
        asyncio.run(_deliver(url.rstrip('/') + '/approve', token, payload))
    except (KeyError, OSError, ValueError, RecursionError, httpx2.HTTPError, httpx2.InvalidURL):
        pass
    return 0


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser('approvals', help='enroll personal hosts and inspect approval observations')
    actions = parser.add_subparsers(dest='action', required=True)
    descriptions = {
        'enroll': 'create a private observation credential for a personal host',
        'setup': 'print Codex user-level observation hook setup',
        'doctor': 'check host, project and observation readiness',
        'trust': 'trust the Git identity reported by an enrolled host',
        'mode': 'enable observation mode for a trusted project',
        'remove': 'revoke a host credential and print cleanup steps',
    }
    for action, description in descriptions.items():
        cmd = actions.add_parser(action, help=description, description=description)
        cmd.add_argument('--host', required=True, help='name of the enrolled personal host')
        if action in ('enroll', 'setup', 'remove'):
            cmd.add_argument('--credential-file', type=Path, help='absolute path to the private host credential file')
        else:
            cmd.set_defaults(credential_file=None)
        cmd.set_defaults(handler=_operator)
        if action in ('setup', 'doctor'):
            cmd.add_argument(
                '--url', default=hosts.DEFAULT_URL, help=f'HTTPS or loopback daemon URL (default: {hosts.DEFAULT_URL})'
            )
        if action == 'setup':
            cmd.add_argument('--client', required=True, choices=['codex'])
        if action == 'doctor':
            cmd.add_argument(
                '--reviewer', choices=['user', 'auto_review'], help='actual fallback seen in a manual probe'
            )
        if action in ('trust', 'mode'):
            cmd.add_argument('--project', required=True, help='canonical Git worktree path reported by that host')
        if action == 'mode':
            cmd.add_argument('observation_mode', choices=['observe'])
    hook = actions.add_parser('hook', help='send a private observation from a trusted user-level Codex hook')
    hook.set_defaults(handler=_hook)
