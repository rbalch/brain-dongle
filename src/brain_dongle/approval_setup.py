"""Read-only checks for a local approval setup."""

import json
import os
import shlex
import shutil
import sys
import tomllib
from pathlib import Path

import httpx2
import psycopg

from brain_dongle import approval_gate, approval_hosts, config, db, systemone


def _codex_config(
    path: Path, label: str, project: str | None = None, *, verbose: bool = True, overrides: list[bool] | None = None
) -> str | None:
    try:
        data = tomllib.loads(path.read_text())
    except FileNotFoundError:
        if verbose:
            print(f'{label} Codex config: missing')
        return None
    except (OSError, ValueError, UnicodeError):
        print(f'{label} Codex config unreadable: {path}')
        return None
    reviewer = data.get('approvals_reviewer')
    if overrides is not None and label == 'Project' and reviewer == 'auto_review':
        overrides.append(True)
    if verbose or reviewer == 'auto_review':
        print(f'{label} reviewer: {reviewer if reviewer in ("user", "auto_review") else "unknown"}')
    projects = data.get('projects')
    selected = projects.get(project) if isinstance(projects, dict) and project else None
    if isinstance(selected, dict) and selected.get('approvals_reviewer') in ('user', 'auto_review'):
        reviewer = selected['approvals_reviewer']
        if overrides is not None and reviewer == 'auto_review':
            overrides.append(True)
        if verbose or reviewer == 'auto_review':
            print(f'{label} selected project reviewer: {reviewer}')
    return reviewer if reviewer in ('user', 'auto_review') else None


def _receiver(url: str, enabled: bool) -> bool:
    if not approval_hosts.trusted_origin(url):
        print('Receiver: blocked, use HTTPS or numeric loopback')
        return False
    try:
        with (
            httpx2.Client(timeout=2, trust_env=False, follow_redirects=False) as client,
            client.stream('POST', url.rstrip('/') + '/approve', content=b'') as response,
        ):
            code = response.status_code
        if code == 401:
            print('Receiver reachable: 401 authentication required')
            return True
        elif code == 404:
            print('Receiver: 404 route unavailable' + ('; possible stale service settings' if enabled else ''))
        else:
            print(f'Receiver: unexpected HTTP {code}')
    except (httpx2.HTTPError, ValueError, OSError):
        print('Receiver: connection unavailable')
    return False


def _database(cfg: config.Config, host: str, path: Path, project: approval_hosts.Project | None) -> bool:
    try:
        token = approval_hosts.read_credential(path)
        credential = 'available and private'
    except (OSError, ValueError, UnicodeError):
        token = None
        credential = 'missing or unsafe permissions or invalid credential'
    print(f'Credential {path}: {credential}')
    try:
        with db.connect(cfg.database_url, connect_timeout=2) as conn:
            row = conn.execute('select credential_hash from approval_hosts where host = %s', (host,)).fetchone()
            print(f'Host {host}: {"enrolled" if row else "missing or not enrolled (new host)"}')
            if row and token:
                print(
                    f'Credential match: {"yes" if row[0] == approval_hosts.digest(token) else "no; broken enrollment"}'
                )
            elif row:
                print('Enrolled host has a missing or unsafe credential; enrollment needs repair')
            print(f'Project trust: {approval_hosts.project_mode(conn, host, project) or "unverified"}')
            return bool(row and token and row[0] == approval_hosts.digest(token))
    except (OSError, psycopg.Error, ValueError):
        print('Database: unavailable')
    return False


def _model(cfg: config.Config) -> bool:
    for name in ('decision_url', 'decision_model'):
        if not getattr(cfg, name):
            print(f'Missing effective option: {name}')
    print(f'Approvals: {"enabled" if cfg.approvals_enabled else "disabled"} (approvals_enabled)')
    transport = approval_gate.model_transport(cfg, timeout=1)
    print(transport.report())
    print(
        f'Predicted live model eligibility: {"eligible" if approval_gate.transport_ready(cfg, transport) else "unavailable"}'
    )
    if cfg.decision_url and cfg.decision_model and transport.kind != 'blocked':
        try:
            systemone.SystemOneClient(cfg.decision_url, cfg.decision_model, timeout=1, transport=transport).health()
            print('Model healthy')
            return True
        except systemone.SystemOneError:
            print('Model unavailable or unhealthy')
    else:
        print('Model health: unknown')
    return False


def hook_command(host: str, path: Path, url: str, click_evidence: bool = False) -> str:
    executable = shutil.which('bdongle')
    command = [str(Path(executable).absolute())] if executable else [sys.executable, '-m', 'brain_dongle.cli']
    flags = [f'BDONGLE_APPROVAL_HOST={host}', f'BDONGLE_APPROVAL_TOKEN_FILE={path}', f'BDONGLE_APPROVAL_URL={url}']
    if click_evidence:
        flags.append('BDONGLE_APPROVAL_EVIDENCE=1')
    return shlex.join(['env', *flags, *command, 'approvals', 'hook'])


def heading(text: str) -> None:
    color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    print(f'\n\033[1;36m{text}\033[0m' if color else f'\n{text}')


def status(label: str, message: str) -> None:
    color = sys.stdout.isatty() and 'NO_COLOR' not in os.environ and os.environ.get('TERM') != 'dumb'
    code = {'Ready': 32, 'Needs action': 33, 'Blocked': 31}[label]
    title = f'\033[{code}m{label}\033[0m' if color else label
    print(f'{title}: {message}')


def preview(host: str, path: Path, url: str, version: str | None, *, checks: dict[str, bool] | None = None) -> int:
    project = approval_hosts.discover_project(str(Path.cwd()))
    heading('Checks')
    print('Checking setup. Next actions follow the results.')
    if checks is None:
        print(f'Host: {host}; Codex version: {version or "unknown"}')
    if project and checks is None:
        print(f'Project: {project.root}; Git common directory: {project.common_dir}; remote: {project.remote}')
    elif not project:
        print('Project Git identity: unknown')
    codex_home = Path(os.environ.get('CODEX_HOME') or Path.home() / '.codex')
    overrides: list[bool] = []
    reviewer = _codex_config(
        codex_home / 'config.toml',
        'User',
        project.root if project else None,
        verbose=checks is None,
        overrides=overrides,
    )
    if project:
        reviewer = (
            _codex_config(
                Path(project.root) / '.codex' / 'config.toml', 'Project', verbose=checks is None, overrides=overrides
            )
            or reviewer
        )
    hooks = codex_home / 'hooks.json'
    installed = 0
    hook_url = url if approval_hosts.trusted_origin(url) else '<blocked receiver URL>'
    expected_hooks = {hook_command(host, path, hook_url), hook_command(host, path, hook_url, True)}
    try:
        data = json.loads(hooks.read_text())
        entries = data.get('hooks', {}) if isinstance(data, dict) else {}
        for event in ('PreToolUse', 'PermissionRequest'):
            values = entries.get(event, []) if isinstance(entries, dict) else []
            found = isinstance(values, list) and any(
                isinstance(item, dict)
                and item.get('matcher') == 'Bash'
                and isinstance(item.get('hooks'), list)
                and any(
                    isinstance(hook, dict)
                    and hook.get('type') == 'command'
                    and hook.get('timeout') == 3
                    and hook.get('command') in expected_hooks
                    for hook in item['hooks']
                )
                for item in values
            )
            if checks is None:
                print(f'Codex {event} hook: {"installed" if found else "missing"}')
            installed += int(found)
    except FileNotFoundError:
        if checks is None:
            print('Codex PreToolUse hook: missing; PermissionRequest hook: missing')
    except (OSError, ValueError, UnicodeError):
        print(f'Codex hooks unreadable: {hooks}')
    try:
        cfg = config.load()
    except (OSError, ValueError):
        print('Effective settings: invalid or unavailable; check decision_url and decision_model')
        _receiver(url, False)
        database_url = os.environ.get('BDONGLE_DATABASE_URL')
        if database_url:
            _database(config.Config(database_url=database_url), host, path, project)
        else:
            print('Database and project trust: unknown until settings are fixed')
        print('Model health and eligibility: unknown until settings are fixed')
        status('Blocked', 'invalid settings.' + (' Preview makes no edits.' if checks is None else ''))
        print('Next action: fix the effective settings, then retry setup.')
        return 1
    credential_ok = _database(cfg, host, path, project)
    receiver_ok = _receiver(url, cfg.approvals_enabled)
    model_ok = _model(cfg)
    if checks is not None:
        checks.update(
            receiver=receiver_ok,
            model=model_ok,
            enabled=cfg.approvals_enabled,
            project=project is not None,
            installed=installed == 2,
            credential=credential_ok,
            override=bool(overrides),
        )
    print('Session policy and actual reviewer proof: unknown. Live mode unavailable.')
    hook = hook_command(host, path, hook_url)
    if checks is None:
        heading('Proposed changes')
        print(f'Proposed hook changes: PreToolUse and PermissionRequest, Bash matcher, timeout 3: {hook}')
    blockers = []
    if not credential_ok:
        blockers.append('enrollment or credential')
    if not receiver_ok:
        blockers.append('receiver')
    if not cfg.approvals_enabled:
        blockers.append('approvals_enabled')
    if not model_ok:
        blockers.append('model')
    if project is None:
        blockers.append('project identity')
    if reviewer == 'auto_review':
        status('Needs action', 'auto_review may override manual review; check the reviewer during verification.')
    if checks is None:
        if blockers:
            status('Blocked', f'{", ".join(blockers)}. Preview makes no edits.')
            print(f'Next action: check {blockers[0]}, then run approvals setup again.')
        else:
            status('Ready', 'checks passed. Preview makes no edits.')
            print('Next action: run approvals setup to continue.')
    return 1 if blockers or reviewer == 'auto_review' else 0
