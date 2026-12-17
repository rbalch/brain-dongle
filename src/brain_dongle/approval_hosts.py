"""Host credential and project identity for observation-only approvals."""

import hashlib
import ipaddress
import json
import os
import re
import stat
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

import psycopg

HOST = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
CODEX_VERSION = re.compile(r'codex-cli \d+\.\d+\.\d+(?:[-+][A-Za-z0-9.+-]+)?')
DEFAULT_URL = 'http://127.0.0.1:8765'


def digest(token: str) -> str:
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def credential_path(host: str) -> Path:
    return Path.home() / '.config' / 'bdongle' / 'approvals' / f'{host}.token'


def write_credential(path: Path, token: str) -> None:
    path.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or parent.st_mode & 0o077:
        raise OSError('credential directory must be private')
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, 'w', encoding='ascii') as stream:
            stream.write(token + '\n')
    except BaseException:
        path.unlink()
        raise


def read_credential(path: Path) -> str:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'r', encoding='ascii') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError('credential file must be private')
        token = stream.read(45).removesuffix('\n')
    if not TOKEN.fullmatch(token):
        raise ValueError('invalid host credential')
    return token


def loopback(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        return ip.ipv4_mapped.is_loopback
    return ip.is_loopback


def trusted_origin(url: str) -> bool:
    if any(c.isspace() or ord(c) < 32 or c in '\\?#@' for c in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    return bool(
        parts.hostname
        and parts.path in ('', '/')
        and port != 0
        and not parts.netloc.endswith(':')
        and (parts.scheme == 'https' or (parts.scheme == 'http' and loopback(parts.hostname)))
    )


def canonical_path(value: str) -> bool:
    path = PurePosixPath(value)
    return (
        path.root == '/'
        and '..' not in path.parts
        and str(path) == value
        and all(ord(ch) >= 32 and ord(ch) != 127 for ch in value)
    )


def normalize_remote(url: str) -> str | None:
    """Compare named network repositories across Git transport spellings."""
    if not url or any(c.isspace() or ord(c) < 32 or c in '\\?#%' for c in url):
        return None
    scp = re.fullmatch(r'(?:git@)?([A-Za-z0-9.-]+):([^:]+)', url)
    if scp and '://' not in url:
        url = f'ssh://{scp[1]}/{scp[2]}'
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return None
    if (
        not host
        or not re.fullmatch(r'[a-z0-9.-]+', host)
        or parts.scheme not in ('https', 'ssh')
        or parts.password is not None
        or parts.username not in ((None, 'git') if parts.scheme == 'ssh' else (None,))
        or parts.netloc.endswith(':')
        or port == 0
    ):
        return None
    names = parts.path.removeprefix('/').removesuffix('/').removesuffix('.git').split('/')
    if len(names) < 2 or any(n in ('.', '..') or not re.fullmatch(r'[A-Za-z0-9_.-]+', n) for n in names):
        return None
    default = 22 if parts.scheme == 'ssh' else 443
    authority = host if port in (None, default) else f'{host}:{port}'
    return '/'.join((authority, *names))


@dataclass(frozen=True)
class Project:
    root: str
    common_dir: str
    remote: str

    def fields(self) -> dict[str, str]:
        return {'project': self.root, 'git_common_dir': self.common_dir, 'git_remote': self.remote}


def project_from_fields(fields: dict[str, str]) -> Project | None:
    root, common, remote = (fields.get(k) for k in ('project', 'git_common_dir', 'git_remote'))
    if root is None or common is None or remote is None:
        return None
    path = PurePosixPath(fields['cwd'])
    if (
        not canonical_path(root)
        or not canonical_path(common)
        or not path.is_relative_to(root)
        or remote not in (normalize_remote('https://' + remote), normalize_remote('ssh://' + remote))
    ):
        return None
    return Project(root, common, remote)


def discover_project(cwd: str) -> Project | None:
    """Read Git identity on the hook host. A registered worktree must own the path."""
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}

    def git(*args: str) -> str:
        return subprocess.check_output(
            ['git', '-C', cwd, *args],
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            encoding='utf-8',
            timeout=0.25,
        )

    try:
        root, common = git('rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir').splitlines()
        root = str(Path(root).resolve(strict=True))
        common = str(Path(common).resolve(strict=True))
        known = git('worktree', 'list', '--porcelain', '-z').split('\0')
        if f'worktree {root}' not in known or not Path(cwd).is_relative_to(root):
            return None
        urls = git('remote', 'get-url', '--all', 'origin').splitlines()
        remote = normalize_remote(urls[0]) if len(urls) == 1 else None
        return Project(root, common, remote) if remote else None
    except (OSError, RuntimeError, subprocess.SubprocessError, ValueError):
        return None


def authenticate(conn: psycopg.Connection, token: str) -> str | None:
    row = conn.execute('select host from approval_hosts where credential_hash = %s', (digest(token),)).fetchone()
    return row[0] if row else None


def proven_path(version: str | None, reviewer: str | None) -> bool:
    """Only a verified Codex adapter may establish local scope and human fallback."""
    # Codex 0.178.0 lacks independent proof for these fields. No production adapter is registered.
    return False


def proven_click(event: dict[str, Any]) -> bool:
    """Only a verified Codex adapter may prove the source of a click event."""
    return False


def project_mode(conn: psycopg.Connection, host: str, project: Project | None) -> str | None:
    if project is None:
        return None
    row = conn.execute(
        'select observe, live_since from approval_projects where host = %s and common_dir = %s and remote = %s',
        (host, project.common_dir, project.remote),
    ).fetchone()
    if row is None:
        return None
    return 'live' if row[1] else 'observe' if row[0] else 'off'


def latest(conn: psycopg.Connection, host: str, root: str | None = None) -> dict[str, str]:
    query = (
        'select e.snapshot from decision_events e join approval_hosts h on h.host = e.host '
        "where e.host = %s and e.kind = 'approval' and e.created_at >= h.enrolled_at"
    )
    if root is None:
        row = conn.execute(query + ' order by e.id desc limit 1', (host,)).fetchone()
    else:
        row = conn.execute(
            query + " and (e.snapshot->>'project' = %s or e.snapshot->>'cwd' = %s) order by e.id desc limit 1",
            (host, root, root),
        ).fetchone()
    return row[0] if row else {}


# Only these attributes can cross the personal host boundary.
_DECISION_ATTRIBUTES = {'event.name', 'conversation.id', 'app.version', 'tool_name', 'call_id', 'decision', 'source'}
_ANSWER = re.compile(r'(?:approved|denied)(?:_[a-z_]{1,60})?|timed_out|abort')
_NATIVE_ID = re.compile(r'[A-Za-z0-9_.:-]{1,256}')
_SHELL_TOOLS = {'exec_command', 'shell_command', 'shell', 'local_shell'}
_SOURCES = {'user': 'user', 'automatedreviewer': 'reviewer', 'automated_reviewer': 'reviewer', 'config': 'config'}


def _objects(parent: dict[str, Any], name: str) -> Iterator[dict[str, Any]]:
    child = parent.get(name)
    if isinstance(child, list):
        yield from (item for item in child if isinstance(item, dict))


def _decision_fields(record: dict[str, Any]) -> dict[str, str] | None:
    fields: dict[str, str] = {}
    for attr in _objects(record, 'attributes'):
        key, value = attr.get('key'), attr.get('value')
        if not isinstance(key, str) or key not in _DECISION_ATTRIBUTES:
            continue
        text = value.get('stringValue') if isinstance(value, dict) else None
        if key in fields or not isinstance(text, str):
            return None
        fields[key] = text
    return fields if fields.get('event.name') == 'codex.tool_decision' else None


def filter_codex_decisions(envelope: dict[str, Any]) -> Iterator[dict[str, str]]:
    """Extract the 0.178.0 decision schema from OTLP/HTTP JSON without retaining the batch."""
    for resource in _objects(envelope, 'resourceLogs'):
        for scope in _objects(resource, 'scopeLogs'):
            for entry in _objects(scope, 'logRecords'):
                fields = _decision_fields(entry)
                if fields is None or fields.get('tool_name') not in _SHELL_TOOLS:
                    continue
                session, call = fields.get('conversation.id', ''), fields.get('call_id', '')
                version = 'codex-cli ' + fields.get('app.version', '')
                decision = fields.get('decision', '')
                nanos = entry.get('timeUnixNano')
                if (
                    not _NATIVE_ID.fullmatch(session)
                    or (call and not _NATIVE_ID.fullmatch(call))
                    or not CODEX_VERSION.fullmatch(version)
                    or not _ANSWER.fullmatch(decision)
                    or not isinstance(nanos, str)
                    or not re.fullmatch(r'[0-9]{1,20}', nanos)
                ):
                    continue
                seconds, fraction = divmod(int(nanos), 10**9)
                when = datetime.fromtimestamp(seconds, UTC) + timedelta(microseconds=fraction // 1000)
                event = {
                    'kind': 'tool_decision',
                    'session_id': session,
                    'version': version,
                    'source': _SOURCES.get(fields.get('source', '').lower(), 'unknown'),
                    'decision': decision,
                    'time': when.isoformat(),
                }
                if call:
                    event['call_id'] = call
                # The exporter supplies a timestamp and call ID, with no log record ID.
                key = json.dumps([event, nanos], sort_keys=True).encode()
                yield {**event, 'event_id': hashlib.sha256(key).hexdigest()}
