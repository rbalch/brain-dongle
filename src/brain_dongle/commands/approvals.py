"""Enroll personal Codex hosts and inspect their approval observation setup."""

import argparse
import asyncio
import hashlib
import io
import json
import os
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tomllib
from contextlib import redirect_stdout
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from uuid import uuid4

import httpx2
import psycopg

from brain_dongle import (
    approval_gate,
    approval_rules,
    approval_setup,
    approval_verify,
    clicks,
    codex_setup,
    config,
    db,
    systemone,
)
from brain_dongle import approval_hosts as hosts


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


def _setup(host: str, path: Path, url: str, click_evidence: bool) -> None:
    if not hosts.trusted_origin(url):
        raise ValueError('transport must use HTTPS or a numeric loopback address')
    if not path.is_absolute():
        raise ValueError('credential file must use an absolute path')
    exe = shutil.which('bdongle')
    command = [str(Path(exe).absolute())] if exe else [sys.executable, '-m', 'brain_dongle.cli']
    hook = {
        'matcher': 'Bash',
        'hooks': [
            {'type': 'command', 'command': approval_setup.hook_command(host, path, url, click_evidence), 'timeout': 3}
        ],
    }
    print(f'On the enrolled host {host}, merge these entries into your user-level ~/.codex/hooks.json.')
    print(json.dumps({'hooks': {'PreToolUse': [hook], 'PermissionRequest': [hook]}}, indent=2))
    print('Set approvals_reviewer = "user" in ~/.codex/config.toml where policy permits.')
    print('Use /hooks in Codex to review and trust these entries. Check the actual fallback in a synthetic prompt.')
    print(f'Optional local decision evidence probe for {clicks.VERSION}. Click voting is unavailable.')
    if not click_evidence:
        print('Run setup with --click-evidence to add PreToolUse evidence delivery to the hook settings.')
    print('Start the filter on this host before Codex:')
    print(
        shlex.join([*command, 'approvals', 'telemetry', '--host', host, '--credential-file', str(path), '--url', url])
    )
    print('For the synthetic probe, merge these settings into your user-level Codex config:')
    print('[otel]')
    print('log_user_prompt = false')
    print('trace_exporter = "none"')
    print('metrics_exporter = "none"')
    print('exporter = { otlp-http = { endpoint = "http://127.0.0.1:4318/v1/logs", protocol = "json", headers = {} } }')
    _cleanup(host, path)


def _cleanup(host: str, path: Path) -> None:
    print(f'To clean up {host}, remove the two bdongle approval hook entries from ~/.codex/hooks.json.')
    print('Stop the local approvals telemetry filter and remove its exporter from ~/.codex/config.toml.')
    print(f'Remove the host credential at {str(path)!r} on the enrolled host and any transfer copies.')


def _doctor(
    conn: psycopg.Connection,
    host: str,
    url: str,
    reviewer: str | None,
    cfg: config.Config,
    project_path: str | None,
    local_ready: bool,
) -> int:
    enrolled = conn.execute('select 1 from approval_hosts where host = %s', (host,)).fetchone() is not None
    selected = hosts.discover_project(str(Path.cwd()))
    root = project_path or (selected.root if selected else None)
    record = hosts.latest(conn, host, root) if root else {}
    version = record.get('codex_version')
    transport = record.get('transport')
    project = hosts.project_from_fields(record)
    remote = bool(project_path and (selected is None or project_path != selected.root))
    if remote:
        print('Remote project evidence only; it cannot establish local readiness.')
    mode = hosts.project_mode(conn, host, project) if project == selected or remote else None
    print(f'Host {host}: {"enrolled" if enrolled else "missing or revoked"}')
    print(f'Codex version at last authenticated observation: {version or "missing"}')
    print(f'Last authenticated transport: {transport or "missing"}')
    trusted_transport = hosts.trusted_origin(url) and transport in ('https', 'loopback')
    print(f'Hook transport readiness: {"verified" if trusted_transport else "unavailable"}')
    model_transport = approval_gate.model_transport(cfg)
    print(model_transport.report())
    print(
        f'Live model transport: {"eligible" if approval_gate.transport_ready(cfg, model_transport) else "unavailable"}'
    )
    print(f'Project trust: {mode or "unverified"}')
    print(f'Reviewer evidence: {reviewer or "missing"} (operator report of actual fallback)')
    evidence_ready = (
        enrolled and bool(version) and trusted_transport and mode in ('observe', 'live') and reviewer == 'user'
    )
    if remote:
        print(f'Remote observation evidence: {"available" if evidence_ready else "unavailable"}')
    ready = local_ready and not remote and evidence_ready
    print(f'Observation readiness: {"ready" if ready else "unavailable"}')
    print(f'Click evidence: unavailable ({clicks.evidence_status(conn, host)}). Keep decisions manual.')
    print('Live mode unavailable.')
    return 0 if ready or (remote and evidence_ready) else 1


def _live_policy(cfg: config.Config, conn: psycopg.Connection, snapshot: dict[str, str]) -> dict:
    if not approval_gate.proven(snapshot):
        raise ValueError('no proven Codex permission and human reviewer path; live mode unavailable')
    if not approval_gate.configured(cfg):
        raise ValueError('live mode needs approval options and an eligible model transport')
    active = approval_gate.policy_for(conn, cfg)
    if active is None:
        raise ValueError('live mode needs an active scored policy for the configured System One model')
    return active


def _trust_or_mode(cfg: config.Config, conn: psycopg.Connection, args: argparse.Namespace) -> int:
    host, path = args.host, args.project
    if not hosts.canonical_path(path):
        raise ValueError('project must be a canonical absolute path on the enrolled host')
    snapshot = hosts.latest(conn, host, path)
    project = hosts.project_from_fields(snapshot)
    if project is None:
        raise ValueError('no unambiguous project identity from this host; first send a synthetic permission request')
    live = args.action == 'mode' and args.observation_mode == 'live'
    verb = 'Trust' if args.action == 'trust' else f'Set {args.observation_mode} mode for'
    print(f'{verb} {host} project {path!r}, Git common directory {project.common_dir!r}, remote {project.remote!r}.')
    if args.action == 'trust' or live:
        print('Changed project scripts may run with approved command privileges in live mode.')
    policy = None
    if live:
        if hosts.project_mode(conn, host, project) is None:
            raise ValueError('trust this exact project before setting live mode')
        policy = _live_policy(cfg, conn, snapshot)
        model_transport = approval_gate.model_transport(cfg)
        if model_transport.kind in ('lan', 'insecure'):
            print(model_transport.report())
        assert cfg.decision_url and cfg.decision_model
        try:
            systemone.SystemOneClient(
                cfg.decision_url, cfg.decision_model, timeout=2, transport=model_transport
            ).health()
        except systemone.SystemOneError:
            raise ValueError('the configured model transport is unavailable') from None
    if not _confirmed():
        return 1
    with conn.transaction():
        approval_gate.lock_modes(conn)
        if not approval_rules.lock_host(conn, host):
            raise ValueError('host enrollment is unavailable')
        current = hosts.latest(conn, host, path)
        if hosts.project_from_fields(current) != project:
            raise ValueError('host project evidence changed; review the new scope')
        if args.action == 'trust':
            conn.execute(
                'insert into approval_projects (host, common_dir, remote) values (%s, %s, %s) '
                'on conflict (host, common_dir) do update set remote=excluded.remote, observe=false '
                'where approval_projects.remote <> excluded.remote',
                (host, project.common_dir, project.remote),
            )
        else:
            if live:
                conn.execute("select pg_advisory_xact_lock(hashtext('decision_policy_activations'))")
                if _live_policy(cfg, conn, current) != policy:
                    raise ValueError('the active scored policy changed; review and confirm again')
            changed = conn.execute(
                'update approval_projects set observe=true, live_since = '
                'case when %s then clock_timestamp() else null end where host=%s and common_dir=%s and remote=%s',
                (live, host, project.common_dir, project.remote),
            )
            if changed.rowcount != 1:
                raise ValueError('trust this exact project before setting its approval mode')
    if args.action == 'trust':
        print('A changed remote starts a new project trust and requires fresh rule evidence.')
    return 0


def _confirmed() -> bool:
    try:
        confirmed = input('Type yes to confirm: ').strip() == 'yes'
    except EOFError:
        confirmed = False
    if not confirmed:
        print('Change cancelled.', file=sys.stderr)
    return confirmed


def _disable_all(args: argparse.Namespace) -> int:
    print('Turn off live approvals for every enrolled project.')
    if not _confirmed():
        return 1
    try:
        with db.connect(config.load().database_url, connect_timeout=2) as conn:
            count = approval_gate.disable(conn)
    except (OSError, psycopg.Error, ValueError):
        print('bdongle approvals: could not disable live approvals', file=sys.stderr)
        return 1
    print(f'Live approvals disabled for {count} projects.')
    return 0


def _local_setup(args: argparse.Namespace) -> int:
    host = args.host or socket.gethostname()
    path = args.credential_file or hosts.credential_path(host)
    if not hosts.HOST.fullmatch(host) or not path.is_absolute() or not hosts.trusted_origin(args.url):
        raise ValueError('invalid host, credential path or receiver URL')
    codex = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    if args.status:
        if args.click_evidence or args.client:
            raise ValueError('incompatible status options')
        approval_verify.global_status(config.load(), host, path, args.url, codex, initialize=False)
        return 0
    if args.verify and hosts.discover_project(str(Path.cwd())) is None:
        print(
            'Guided verification requires a Git checkout with an origin. Run approvals setup for global installation.'
        )
        return 1
    checks: dict[str, bool] = {}
    terminal = sys.stdout.isatty()

    class Report(io.StringIO):
        def isatty(self) -> bool:
            return terminal

    report = Report()
    with redirect_stdout(report):
        approval_setup.preview(host, path, args.url, _installed_version(), checks=checks)
    approval_setup.heading('Setup summary')
    if checks.get('receiver') and checks.get('model'):
        approval_setup.status('Ready', 'receiver and model responded')
    else:
        if checks.get('receiver'):
            approval_setup.status('Ready', 'receiver responded')
        if checks.get('model'):
            approval_setup.status('Ready', 'model responded')
    blocked = [name for name in ('receiver', 'model', 'enabled') if not checks.get(name)]
    if blocked:
        approval_setup.status('Blocked', ', '.join(blocked))
        count = len(blocked)
        print(f'{count} check{"s" if count != 1 else ""} need{"s" if count == 1 else ""} action.')
    elif not (checks.get('installed') and checks.get('credential')):
        approval_setup.status('Needs action', 'installation confirmation required')
    print(report.getvalue(), end='')
    if not sys.stdin.isatty():
        print('Interactive confirmation requires a terminal; no changes made.')
        return 1
    cfg = config.load()
    receiver_ok = checks.get('receiver', False)
    model_ok = checks.get('model', False)
    project = hosts.discover_project(str(Path.cwd()))
    if not receiver_ok or not model_ok or not cfg.approvals_enabled:
        approval_setup.status('Blocked', 'Setup cannot continue until the failed check is fixed.')
        if not receiver_ok:
            print('Next action: check the receiver URL and service, then retry setup.')
        elif not cfg.approvals_enabled:
            print('Next action: enable approvals_enabled in the effective settings, then retry setup.')
        elif not model_ok:
            print('Next action: check decision_url, decision_model and model service, then retry setup.')
        else:
            print('Next action: run setup from the intended Git checkout.')
        return 1
    # Git path protection must work even when origin is absent or unusable.
    env = {k: v for k, v in os.environ.items() if not k.startswith('GIT_')}
    try:
        roots = subprocess.check_output(
            ['git', 'rev-parse', '--path-format=absolute', '--show-toplevel', '--git-common-dir'],
            env=env,
            stdin=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            encoding='utf-8',
            timeout=0.25,
        ).splitlines()
        protected = tuple(Path(root).resolve() for root in roots)
    except (OSError, subprocess.SubprocessError):
        protected = ()
        if any((parent / '.git').exists() for parent in (Path.cwd(), *Path.cwd().parents)):
            raise ValueError('cannot verify project paths') from None
    candidates = (path.resolve(), codex.resolve(), Path(os.path.abspath(path)), Path(os.path.abspath(codex)))
    if any(candidate.is_relative_to(root) for candidate in candidates for root in protected) or any(
        part.name == '.git' or (part / '.git').exists() or (part / '.git').is_symlink()
        for candidate in candidates
        for part in (candidate, *candidate.parents)
    ):
        raise ValueError('unsafe credential or Codex home inside project')
    for candidate in (path.resolve(), codex.resolve()):
        existing = candidate
        while not existing.exists():
            existing = existing.parent
        if not existing.is_dir():
            existing = existing.parent
        try:
            result = subprocess.run(
                ['git', '-C', str(existing), 'rev-parse', '--git-dir'],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=0.25,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError('cannot verify destination paths') from exc
        if result.returncode == 0:
            raise ValueError('unsafe credential or Codex home inside project')
    if not codex.is_absolute():
        raise ValueError('unsafe Codex home path')
    project_override = False
    if project is not None:
        project_data, _ = codex_setup.read_file(Path(project.root) / '.codex' / 'config.toml')
        if project_data is not None:
            project_override = tomllib.loads(project_data.decode('utf-8')).get('approvals_reviewer') == 'auto_review'
    user_config, _ = codex_setup.read_file(codex / 'config.toml')
    if user_config is not None:
        user_data = tomllib.loads(user_config.decode('utf-8'))
        projects = user_data.get('projects', {})
        selected = projects.get(project.root, {}) if project and isinstance(projects, dict) else {}
        if isinstance(selected, dict) and selected.get('approvals_reviewer') == 'auto_review':
            project_override = True
    # Resume without repeating an install confirmation when both hooks and enrollment already match.
    unchanged = codex_setup.prepare(codex, host, path, args.url, False)
    if all(change.before == change.after for change in unchanged):
        try:
            existing_token = hosts.read_credential(path)
            with db.connect(cfg.database_url, connect_timeout=2) as conn:
                enrolled = hosts.authenticate(conn, existing_token) == host
        except (OSError, ValueError, UnicodeError):
            enrolled = False
        if enrolled:
            print('Codex hooks and enrollment already match; installation unchanged.')
            approval_verify.global_status(cfg, host, path, args.url, codex, initialize=True)
            if args.verify:
                if project is None:
                    print('Guided verification requires a checkout with an origin.')
                    return 1
                return approval_verify.verify(cfg, host, path, args.url, codex, project)
            return 0
    approval_setup.heading('Proposed changes')
    print('Install user-wide hooks and enroll this host. The next request can check delivery.')
    print('Commands and descriptions go to the receiver and model and can contain secrets.')
    print('Capture may start before project trust. User settings apply globally.')
    print('Next action: confirm installation in this terminal.')
    if not _confirmed():
        return 1
    if project_override:
        print('Project auto_review overrides the user setting. Use a session override to select user review.')
    else:
        print('Manual review is not confirmed. Select the user reviewer in Codex if needed.')
    reviewer = False
    if args.verify and not project_override:
        print('Set the global approvals reviewer to user?')
        reviewer = _confirmed()
    changes = codex_setup.prepare(codex, host, path, args.url, reviewer)
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        row = conn.execute('select credential_hash from approval_hosts where host = %s', (host,)).fetchone()
        exists = path.exists() or path.is_symlink()
        if row:
            try:
                token = hosts.read_credential(path)
            except (OSError, ValueError, UnicodeError) as exc:
                raise ValueError('enrolled host has missing or unsafe credential') from exc
            if hosts.digest(token) != row[0]:
                raise ValueError('credential mismatch; enrollment needs repair')
        elif exists:
            raise ValueError('credential exists without enrollment; repair before setup')
        else:
            token = secrets.token_urlsafe(32)
            written = False
            try:
                with conn.transaction():
                    conn.execute(
                        'insert into approval_hosts (host, credential_hash) values (%s, %s)',
                        (host, hosts.digest(token)),
                    )
                    hosts.write_credential(path, token)
                    written = True
                conn.commit()
            except (OSError, psycopg.Error):
                if written:
                    path.unlink()
                raise
    if any(change.path == codex / 'hooks.json' and change.before != change.after for change in changes):
        approval_verify.invalidate_global(path)
    count = codex_setup.apply(changes)
    if any(change.before != change.after for change in codex_setup.prepare(codex, host, path, args.url, False)):
        raise ValueError('hook installation did not match')
    print(f'{count} Codex files changed. Installation complete.')
    approval_verify.global_status(cfg, host, path, args.url, codex, initialize=True)
    if args.verify:
        if project is None:
            print('Guided verification requires a checkout with an origin.')
            return 1
        return approval_verify.verify(cfg, host, path, args.url, codex, project)
    return 0


def _operator(args: argparse.Namespace) -> int:
    if args.action == 'setup' and args.print_only:
        try:
            host = args.host or socket.gethostname()
            _setup(host, args.credential_file or hosts.credential_path(host), args.url, args.click_evidence)
        except (OSError, ValueError):
            print('bdongle approvals: invalid print-only setup options', file=sys.stderr)
            return 1
        return 0
    if args.action == 'setup' and args.preview:
        host = args.host or socket.gethostname()
        if not hosts.HOST.fullmatch(host):
            print('bdongle approvals: invalid host name', file=sys.stderr)
            return 1
        return approval_setup.preview(
            host, args.credential_file or hosts.credential_path(host), args.url, _installed_version()
        )
    if args.action == 'setup' and (not args.host or args.status):
        try:
            return _local_setup(args)
        except (OSError, ValueError, TypeError, psycopg.Error):
            print(
                'bdongle approvals: invalid or unsafe config, credential, enrollment, or concurrent edit; inspect private backups and retry',
                file=sys.stderr,
            )
            return 1
    if not args.host:
        print('bdongle approvals: --host is required', file=sys.stderr)
        return 1
    if not hosts.HOST.fullmatch(args.host):
        print('bdongle approvals: invalid host name', file=sys.stderr)
        return 1
    path = args.credential_file or hosts.credential_path(args.host)
    try:
        if args.action == 'setup':
            if not args.client:
                raise ValueError('--client is required')
            _setup(args.host, path, args.url, args.click_evidence)
            return 0
        if args.action == 'doctor':
            local_result = approval_setup.preview(args.host, path, args.url, _installed_version())
            if args.reviewer is None:
                print('Observation readiness: unavailable (reviewer evidence missing)')
                return 1
        cfg = config.load()
        with db.connect(cfg.database_url, connect_timeout=2) as conn:
            if args.action == 'test':
                if args.fixture == 'fourth-request':
                    approval_gate.demo(conn, args.host)
                else:
                    clicks.demo(conn, args.host)
                return 0
            if args.action == 'doctor':
                return _doctor(conn, args.host, args.url, args.reviewer, cfg, args.project, local_result == 0)
            if args.action in ('trust', 'mode'):
                return _trust_or_mode(cfg, conn, args)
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


async def _deliver(url: str, token: str, payload: dict[str, str]) -> bool:
    headers = {'Authorization': f'Bearer {token}'}
    async with httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client:
        for _ in range(2):
            try:
                async with asyncio.timeout(0.8), client.stream('POST', url, headers=headers, json=payload) as response:
                    if response.status_code not in (502, 503, 504):
                        return response.is_success
            except (TimeoutError, httpx2.TransportError):
                continue
    return False


async def _permission_reply(url: str, token: str, payload: dict[str, str]) -> bool:
    try:
        async with (
            asyncio.timeout(approval_gate.HOOK_SECONDS),
            httpx2.AsyncClient(trust_env=False, follow_redirects=False) as client,
            client.stream('POST', url, headers={'Authorization': f'Bearer {token}'}, json=payload) as response,
        ):
            if response.status_code != 200:
                return False
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=1024):
                body.extend(chunk)
                if len(body) > 1024:
                    return False

            # Only the exact allow shape can reach Codex. Reject duplicate fields too.
            def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
                obj = dict(pairs)
                if len(obj) != len(pairs):
                    raise ValueError('duplicate response field')
                return obj

            return json.loads(body, object_pairs_hook=unique) == approval_gate.ALLOW
    except (TimeoutError, httpx2.HTTPError, ValueError, RecursionError):
        return False


def _hook(_: argparse.Namespace) -> int:
    try:
        raw = sys.stdin.buffer.read(65537)
        if len(raw) > 65536:
            return 0
        event = json.loads(raw)
        if not isinstance(event, dict) or event.get('tool_name') != 'Bash':
            return 0
        name = event.get('hook_event_name')
        if name == 'PreToolUse':
            if os.environ.get('BDONGLE_APPROVAL_EVIDENCE') != '1' or event.get('review_only'):
                return 0
            if event.get('tool_target_is_remote') or event.get('parent_tool_use_id'):
                return 0
        elif name != 'PermissionRequest':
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
        reviewer = event.get('reviewer')
        has_proof = (
            reviewer == 'user'
            and hosts.proven_path(version, reviewer)
            and project is not None
            and not event.get('review_only')
            and not event.get('tool_target_is_remote')
            and not event.get('parent_tool_use_id')
            and action.keys() <= {'command', 'description'}
        )
        if name == 'PermissionRequest':
            if version:
                payload['codex_version'] = version
            endpoint = url.rstrip('/') + '/approve'
            if has_proof:
                payload['reviewer'] = reviewer
                if asyncio.run(_permission_reply(endpoint, token, payload)):
                    print(json.dumps(approval_gate.ALLOW))
            else:
                asyncio.run(_deliver(endpoint, token, payload))
        elif version:
            pre = {key: payload[key] for key in ('host', *clicks.SCOPE, 'time') if key in payload}
            pre.update(kind='pre_tool_use', version=version, event_id=payload['request_id'])
            if has_proof:
                pre['permission_class'] = approval_rules.LOCAL_BASH
            call = event.get('tool_use_id')
            if isinstance(call, str) and call:
                pre['call_id'] = call
                identity = json.dumps([pre['session_id'], pre['turn_id'], call]).encode()
                pre['event_id'] = hashlib.sha256(identity).hexdigest()
            asyncio.run(_deliver(url.rstrip('/') + clicks.ROUTE, token, pre))
    except (KeyError, OSError, ValueError, RecursionError, httpx2.HTTPError, httpx2.InvalidURL):
        pass
    return 0


def _telemetry(args: argparse.Namespace) -> int:
    host, url = args.host, args.url
    credential = args.credential_file or hosts.credential_path(host)
    if not hosts.HOST.fullmatch(host) or not hosts.trusted_origin(url) or not credential.is_absolute():
        print('bdongle approvals: use an enrolled host, trusted URL and absolute credential path', file=sys.stderr)
        return 1

    async def forward(items: list[dict[str, str]]) -> bool:
        # Bound the whole batch. Successful rows tolerate retries after a partial delivery.
        try:
            async with asyncio.timeout(4):
                for item in items:
                    if not await _deliver(url.rstrip('/') + clicks.ROUTE, token, {**item, 'host': host}):
                        return False
        except TimeoutError:
            return False
        return True

    class Logs(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            if self.path != '/v1/logs':
                self.send_error(404)
                return
            if self.headers.get_content_type() != 'application/json' or self.headers.get('Content-Encoding'):
                self.send_error(415)
                return
            try:
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= 1024 * 1024:
                    self.send_error(413)
                    return
                self.connection.settimeout(3)
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise TypeError
                items = list(hosts.filter_codex_decisions(data))
            except (OSError, OverflowError, ValueError, TypeError, RecursionError):
                self.send_error(400)
                return
            if not asyncio.run(forward(items)):
                self.send_error(503)
                return
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(b'{}')

        def log_message(self, format: str, *args: object) -> None:
            # Request lines and exporter data stay off stdout and stderr.
            pass

    try:
        token = hosts.read_credential(credential)
        with HTTPServer(('127.0.0.1', args.port), Logs) as receiver:
            print(f'http://127.0.0.1:{receiver.server_port}/v1/logs', flush=True)
            receiver.serve_forever()
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, OverflowError):
        print('bdongle approvals: could not read the private credential or start the local filter', file=sys.stderr)
        return 1
    return 0


def _print_action(action: list[str] | tuple[str, ...]) -> None:
    if tuple(action[:2]) == ('gh', 'pr'):
        _, _, operation, repo, base, *options = action
        print(f'  GitHub {operation} in {repo}, base {base!r}, options {shlex.join(options) or "none"}')
    else:
        print(f'  Action: {shlex.join(action)}')


def _print_request(scope: approval_rules.Scope) -> None:
    _print_action(scope.action)
    if scope.pull is not None:
        print(f'  PR #{scope.pull.number}, verified head {scope.pull.head}')


def _print_rule(rule: approval_rules.Rule) -> None:
    source = f' ({rule.grant_source})' if rule.grant_source else ''
    suffix = '' if rule.current_trust else ' — project trust changed or was removed'
    print(f'Rule {rule.id}: {rule.status}{source}, {len(rule.vote_ids)} votes, generation {rule.generation}{suffix}')
    print(f'  Host {rule.host}, Git common directory {rule.common_dir!r}, remote {rule.remote!r}')
    print(f'  relative cwd {rule.relative_cwd!r}, permission class {rule.permission_class!r}')
    _print_action(rule.action)
    print(f'  Worktrees: {", ".join(repr(root) for root in rule.worktrees)}')
    print(f'  Verified votes: {", ".join(rule.vote_ids) or "none"}')
    if rule.reason:
        evidence = f' ({rule.evidence_id})' if rule.evidence_id else ''
        print(f'  Reason: {rule.reason}{evidence}')


def _rule_operator(args: argparse.Namespace) -> int:
    try:
        cfg = config.load()
        with db.connect(cfg.database_url, connect_timeout=2) as conn:
            if args.action == 'rules':
                if not hosts.HOST.fullmatch(args.host):
                    raise ValueError('invalid host name')
                rows = approval_rules.listing(conn, args.host, args.project)
                for rule in rows:
                    _print_rule(rule)
                if not rows:
                    print('No matching rules. Live requests stay manual when permission scope or clicks are unproven.')
                return 0
            if args.action == 'grant':
                preview = approval_rules.preview_grant(conn, args.case)
                scope = preview.scope
                print(
                    f'Grant case {preview.case_id} on {preview.host}, worktree {scope.root!r}, '
                    f'Git common directory {scope.common_dir!r}, remote {scope.remote!r}, '
                    f'relative cwd {scope.relative_cwd!r}, permission class {approval_rules.LOCAL_BASH!r}.'
                )
                _print_request(scope)
                if not _confirmed():
                    return 1
                _print_rule(approval_rules.grant(conn, preview))
                return 0
            if args.action == 'explain' and args.case is not None:
                try:
                    scope, matching = approval_rules.inspect_case(conn, args.case)
                except ValueError as exc:
                    print(f'Manual: {exc}')
                    return 0
                _print_request(scope)
                if matching is None:
                    print('Manual: no eligible rule for this request')
                else:
                    print(f'Rule {matching.id} makes this request eligible for policy checks.')
                return 0
            rule = approval_rules.get(conn, args.rule_id)
            _print_rule(rule)
            if args.action == 'revoke':
                print(f'Revoke rule {rule.id} for this exact scope.')
                if not _confirmed():
                    return 1
                _print_rule(approval_rules.revoke(conn, rule.id))
            else:
                print('Match uses this host, current Git trust, relative cwd, command arguments and permission class.')
                if rule.action[:2] == ['gh', 'pr']:
                    print('GitHub requests also require a current verified base and an exact head guard for merges.')
                    if rule.vote_ids:
                        for number, head, vote_id in approval_rules.github_votes(
                            conn, rule, clicks.votes(conn, rule.host)
                        ):
                            print(f'  PR #{number}, verified head {head}, vote {vote_id}')
                for when, status, source, ids, reason, evidence, generation in approval_rules.history(conn, rule.id):
                    details = ', '.join(str(value) for value in (source, reason, evidence) if value)
                    print(f'  {when.isoformat()} {status}, generation {generation}, votes {ids!r} {details}'.rstrip())
            return 0
    except (psycopg.Error, OSError, TypeError):
        print('bdongle approvals: could not access the private database', file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f'bdongle approvals: {exc}', file=sys.stderr)
        return 1


def _rule_id(value: str) -> int:
    if not value.isascii() or not value.isdecimal() or len(value) > 19 or not 0 < int(value) <= 2**63 - 1:
        raise argparse.ArgumentTypeError('expected a positive database ID')
    return int(value)


def _register_rules(actions: argparse._SubParsersAction) -> None:
    help_by_action = {
        'rules': 'list approval rules for a verified project',
        'explain': 'show the scope and evidence for an approval rule',
        'grant': 'confirm eligibility for the exact scope of a trusted case',
        'revoke': 'confirm revocation of an approval rule',
    }
    for action, summary in help_by_action.items():
        command = actions.add_parser(action, help=summary, description=f'{summary}. {approval_rules.HELP}')
        command.set_defaults(handler=_rule_operator)
        if action == 'rules':
            command.add_argument('--host', required=True, help='name of the enrolled personal host')
            command.add_argument('--project', required=True, help='canonical worktree path on that host')
        elif action == 'grant':
            command.add_argument('--case', required=True, type=_rule_id, help='trusted approval case ID')
        elif action == 'explain':
            target = command.add_mutually_exclusive_group(required=True)
            target.add_argument('rule_id', nargs='?', type=_rule_id, help='approval rule ID')
            target.add_argument('--case', type=_rule_id, help='inspect whether an approval case matches a rule')
        else:
            command.add_argument('rule_id', type=_rule_id, help='approval rule ID')


def register(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser('approvals', help='enroll personal hosts and inspect approval observations')
    actions = parser.add_subparsers(dest='action', required=True)
    descriptions = {
        'enroll': 'create a private observation credential for a personal host',
        'setup': 'install and verify local Codex hooks, or preview the changes',
        'doctor': 'check host, project and observation readiness',
        'trust': 'trust the Git identity reported by an enrolled host',
        'mode': 'set observe or live mode for a trusted project',
        'remove': 'revoke a host credential and print cleanup steps',
        'test': 'run an isolated synthetic approval fixture',
    }
    for action, description in descriptions.items():
        cmd = actions.add_parser(action, help=description, description=description)
        cmd.add_argument('--host', required=action != 'setup', help='name of the enrolled personal host')
        if action in ('enroll', 'setup', 'remove', 'doctor'):
            cmd.add_argument('--credential-file', type=Path, help='absolute path to the private host credential file')
        else:
            cmd.set_defaults(credential_file=None)
        cmd.set_defaults(handler=_operator)
        if action in ('setup', 'doctor'):
            cmd.add_argument(
                '--url', default=hosts.DEFAULT_URL, help=f'HTTPS or loopback daemon URL (default: {hosts.DEFAULT_URL})'
            )
        if action == 'setup':
            cmd.add_argument('--client', choices=['codex'])
            setup_mode = cmd.add_mutually_exclusive_group()
            setup_mode.add_argument('--verify', action='store_true', help='run the guided project verification')
            setup_mode.add_argument('--status', action='store_true', help='read installation and delivery status')
            setup_mode.add_argument(
                '--preview', action='store_true', help='inspect checks and proposed hooks without edits'
            )
            setup_mode.add_argument(
                '--print-only', action='store_true', help='print scripted hook settings without edits'
            )
            cmd.add_argument(
                '--click-evidence', action='store_true', help='enable PreToolUse delivery in the printed settings'
            )
        if action == 'doctor':
            cmd.add_argument('--project', help='remote project path for evidence inspection')
            cmd.add_argument(
                '--reviewer', choices=['user', 'auto_review'], help='actual fallback seen in a manual probe'
            )
        if action in ('trust', 'mode'):
            cmd.add_argument('--project', required=True, help='canonical Git worktree path reported by that host')
        if action == 'mode':
            cmd.add_argument('observation_mode', choices=['observe', 'live'])
        if action == 'test':
            cmd.add_argument(
                '--fixture', required=True, choices=['human-clicks', 'fourth-request'], help='synthetic fixture to run'
            )
    disable = actions.add_parser('disable', help='turn off live approvals on every host')
    disable.add_argument('--all', required=True, action='store_true', help='disable every live project')
    disable.set_defaults(handler=_disable_all)
    _register_rules(actions)
    hook = actions.add_parser('hook', help='send a private observation from a trusted user-level Codex hook')
    hook.set_defaults(handler=_hook)

    telemetry = actions.add_parser('telemetry', help='filter local Codex OTLP logs down to decision fields')
    telemetry.add_argument('--host', required=True, help='name of the enrolled personal host')
    telemetry.add_argument('--credential-file', type=Path, help='absolute path to the private host credential file')
    telemetry.add_argument('--url', default=hosts.DEFAULT_URL, help='HTTPS or loopback daemon URL')
    telemetry.add_argument('--port', type=int, default=4318, help='port on 127.0.0.1 (default: 4318)')
    telemetry.set_defaults(handler=_telemetry)
