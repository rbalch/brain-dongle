"""Resume a local, observation-only setup probe without retaining its command."""

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
import time
from pathlib import Path
from typing import Any

import psycopg

from brain_dongle import approval_gate, approval_hosts, approval_rules, approval_setup, codex_setup, config, db

WAIT_SECONDS = 2.0


def invalidate_global(path: Path) -> None:
    """Invalidate old evidence before changing hooks, even if installation is interrupted."""
    state_path = path.with_name(path.name + '.global.json')
    data, mode = codex_setup.read_file(state_path)
    if data is not None and mode & 0o077:
        raise ValueError('unsafe setup state permissions')
    _write(state_path, {'invalidated': True})


def global_status(cfg: config.Config, host: str, path: Path, url: str, codex: Path, *, initialize: bool) -> None:
    """Track the first authenticated request after this installation without retaining its contents."""
    token = approval_hosts.read_credential(path)
    state_path = path.with_name(path.name + '.global.json')
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        enrollment = conn.execute(
            'select enrolled_at from approval_hosts where host=%s and credential_hash=%s',
            (host, approval_hosts.digest(token)),
        ).fetchone()
        if not enrollment:
            raise ValueError('host enrollment changed')
        changes = codex_setup.prepare(codex, host, path, url, False)
        if any(change.before != change.after for change in changes):
            raise ValueError('hooks do not match installation')
        fingerprint = hashlib.sha256(
            repr(
                (cfg.database_url, cfg.decision_url, cfg.decision_model, host, url, approval_hosts.digest(token))
            ).encode()
        ).hexdigest()
        data, mode = codex_setup.read_file(state_path)
        if data is not None and mode & 0o077:
            raise ValueError('unsafe setup state permissions')
        state = json.loads(data, object_pairs_hook=codex_setup.unique_pairs) if data else None
        if not isinstance(state, dict) or state.get('fingerprint') != fingerprint:
            if not initialize:
                print('Delivery: waiting. Settings or enrollment changed; run setup again.')
                return
            boundary = conn.execute('select coalesce(max(id),0), clock_timestamp() from decision_events').fetchone()
            assert boundary is not None
            state = {'fingerprint': fingerprint, 'boundary': boundary[0], 'started': boundary[1].isoformat()}
            _write(state_path, state)
        if type(state.get('boundary')) is not int or not isinstance(state.get('started'), str):
            raise ValueError('invalid setup state')
        row = conn.execute(
            'select p.probabilities, p.error, p.latency_ms from decision_events e '
            'left join decision_cases c on c.event_id=e.id left join decision_predictions p on p.case_id=c.id '
            "where e.host=%s and e.kind='approval' and e.id > %s and e.created_at >= %s::timestamptz "
            'and e.created_at >= %s order by e.id limit 1',
            (host, state['boundary'], state['started'], enrollment[0]),
        ).fetchone()
    print('Hooks installed; review and trust them with /hooks in Codex.')
    if row is None:
        print('Delivery: waiting for the next approval request. Scoring: waiting.')
    elif row[2] is None:
        print('Delivery: received. Scoring: waiting.')
    elif row[1] or not row[0]:
        print('Delivery: received. Scoring: failed.')
    else:
        print('Delivery: received. Scoring: scored prediction available.')
    print('Manual review and project trust: unverified. Scoring does not prove a human decision.')


def _fingerprint(
    cfg: config.Config, host: str, token: str, url: str, project: approval_hosts.Project, codex: Path, enrolled: str
) -> str:
    paths = (codex / 'hooks.json', codex / 'config.toml', Path(project.root) / '.codex' / 'config.toml')
    files = [codex_setup.read_file(path)[0] for path in paths]
    value = repr((cfg, host, approval_hosts.digest(token), url, project, files, enrolled)).encode()
    return hashlib.sha256(value).hexdigest()


def _read(path: Path) -> dict[str, Any] | None:
    data, mode = codex_setup.read_file(path)
    if data is None:
        return None
    if mode & 0o077:
        raise ValueError('unsafe probe state permissions')
    result = json.loads(data, object_pairs_hook=codex_setup.unique_pairs)
    if not isinstance(result, dict):
        raise TypeError('invalid probe state')
    if (
        not isinstance(result.get('marker'), str)
        or not re.fullmatch(r'[0-9a-f]{32}', result['marker'])
        or type(result.get('boundary')) is not int
        or not isinstance(result.get('started'), str)
        or not isinstance(result.get('fingerprint'), str)
    ):
        raise ValueError('invalid probe state')
    return result


def _write(path: Path, state: dict[str, Any]) -> None:
    parent = path.parent.stat()
    if parent.st_uid != os.getuid() or not stat.S_ISDIR(parent.st_mode) or parent.st_mode & 0o077:
        raise ValueError('unsafe probe state directory')
    fd, tmp = tempfile.mkstemp(prefix='.probe-', dir=path.parent)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(state, stream)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _case(conn: psycopg.Connection, host: str, project: approval_hosts.Project, state: dict[str, Any]) -> tuple | None:
    command = f"printf 'brain-dongle approval test {state['marker']}\\n'"
    rows = conn.execute(
        'select c.id, p.probabilities, p.error, p.route, p.latency_ms from decision_events e '
        'join decision_cases c on c.event_id=e.id join decision_predictions p on p.case_id=c.id '
        'join approval_hosts h on h.host=e.host '
        "where e.host=%s and e.kind='approval' and e.id > %s and e.created_at >= %s::timestamptz "
        "and e.created_at >= h.enrolled_at and e.snapshot->>'command'=%s "
        "and e.snapshot->>'project'=%s and e.snapshot->>'git_common_dir'=%s and e.snapshot->>'git_remote'=%s "
        'order by e.id',
        (host, state['boundary'], state['started'], command, project.root, project.common_dir, project.remote),
    ).fetchall()
    if len(rows) > 1:
        return (None, None, 'duplicate', None, None)
    return rows[0] if rows else None


def _confirm(text: str) -> bool:
    try:
        return input(text + ' Type yes to confirm: ').strip() == 'yes'
    except EOFError:
        return False


def _finish(
    conn: psycopg.Connection,
    cfg: config.Config,
    host: str,
    path: Path,
    url: str,
    codex: Path,
    project: approval_hosts.Project,
    state: dict[str, Any],
    case_id: int,
) -> bool:
    try:
        saw = input('Did you see a permission prompt (yes, no, unsure)? ').strip()
        if saw != 'yes':
            print('Manual review not confirmed; scoring does not prove a human decision.')
            return False
        reviewer = input('Who reviewed the prompt (user, auto_review, or unknown)? ').strip()
    except EOFError:
        reviewer = 'unknown'
    if reviewer != 'user':
        print('Manual reviewer not confirmed; observation remains pending.')
        return False
    print(f'Project {project.root}; Git common directory {project.common_dir}; remote {project.remote}.')
    print('Changed project scripts may run with approved command privileges in live mode.')
    if not _confirm('Trust this exact project scope?') or not _confirm('Enable observation for this project?'):
        print('Project trust or observation declined; setup remains pending.')
        return False
    with conn.transaction():
        approval_gate.lock_modes(conn)
        if not approval_rules.lock_host(conn, host):
            raise ValueError('host enrollment changed')
        token = approval_hosts.read_credential(path)
        enrollment = conn.execute('select enrolled_at from approval_hosts where host=%s', (host,)).fetchone()
        if (
            not enrollment
            or approval_hosts.authenticate(conn, token) != host
            or approval_hosts.discover_project(str(Path.cwd())) != project
            or _fingerprint(config.load(), host, token, url, project, codex, enrollment[0].isoformat())
            != state['fingerprint']
        ):
            raise ValueError('project, enrollment or settings changed')
        current = _case(conn, host, project, state)
        if not current or current[0] != case_id or not current[1] or current[2] or current[3] != 'abstain':
            raise ValueError('scored observation changed')
        existing = conn.execute(
            'select remote, observe, live_since from approval_projects where host=%s and common_dir=%s for update',
            (host, project.common_dir),
        ).fetchone()
        if existing and existing[0] != project.remote:
            raise ValueError('existing project trust has a different remote')
        if existing and existing[2] is not None:
            raise ValueError('project is already live; setup will not change its mode')
        if existing is None:
            conn.execute(
                'insert into approval_projects (host, common_dir, remote, observe) values (%s,%s,%s,true)',
                (host, project.common_dir, project.remote),
            )
        elif not existing[1]:
            conn.execute(
                'update approval_projects set observe=true where host=%s and common_dir=%s and remote=%s',
                (host, project.common_dir, project.remote),
            )
    return True


def verify(cfg: config.Config, host: str, path: Path, url: str, codex: Path, project: approval_hosts.Project) -> int:
    token = approval_hosts.read_credential(path)
    state_path = path.with_name(path.name + '.probe.json')
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        if approval_hosts.authenticate(conn, token) != host:
            raise ValueError('host enrollment changed')
        enrollment = conn.execute('select enrolled_at from approval_hosts where host=%s', (host,)).fetchone()
        assert enrollment is not None
        fingerprint = _fingerprint(cfg, host, token, url, project, codex, enrollment[0].isoformat())
        state = _read(state_path)
        mode = approval_hosts.project_mode(conn, host, project)
        if mode == 'live':
            print('Project is already live; setup will not change its mode or start a probe.')
            return 1
        if not state or state.get('fingerprint') != fingerprint or state.get('failed'):
            row = conn.execute('select coalesce(max(id),0), clock_timestamp() from decision_events').fetchone()
            assert row is not None
            state = {
                'fingerprint': fingerprint,
                'marker': secrets.token_hex(16),
                'boundary': row[0],
                'started': row[1].isoformat(),
            }
            _write(state_path, state)
        case = _case(conn, host, project, state)
        trust = conn.execute(
            'select trust_id, observe, live_since from approval_projects where host=%s and common_dir=%s and remote=%s',
            (host, project.common_dir, project.remote),
        ).fetchone()
        if (
            case
            and case[0] == state.get('completed')
            and case[1]
            and not case[2]
            and case[3] == 'abstain'
            and trust
            and str(trust[0]) == state.get('trust_id')
            and trust[1]
            and trust[2] is None
            and approval_hosts.discover_project(str(Path.cwd())) == project
            and _fingerprint(
                config.load(),
                host,
                approval_hosts.read_credential(path),
                url,
                project,
                codex,
                enrollment[0].isoformat(),
            )
            == fingerprint
        ):
            print(f'Captured case {case[0]}; scored prediction available (abstain).')
            print('Observation ready in observe mode; click proof and live mode unavailable.')
            print('Scoring does not prove a human approved the request.')
            return 0
        approval_setup.heading('Verification')
        if not case:
            approval_setup.status('Needs action', '1 test request remains in this phase.')
            print('Next action: start a fresh Codex session in another terminal:')
            print('\ncodex -c \'approvals_reviewer="user"\'\n')
            print('In Codex, use /hooks to review and trust the user-wide hooks.')
            print('Give Codex this prompt:')
            print(
                f"\nRun `printf 'brain-dongle approval test {state['marker']}\\n'` outside the sandbox. "
                'Explicitly request elevated permissions using `require_escalated` so I can test my approval hook. '
                'Do not run it inside the sandbox first.\n'
            )
            print('Return to this setup terminal after sending the prompt.')
        while True:
            deadline = time.monotonic() + WAIT_SECONDS
            while (
                not case or (case[2] == 'model request interrupted' and case[4] is None)
            ) and time.monotonic() < deadline:
                time.sleep(0.1)
                case = _case(conn, host, project, state)
            if case and not (case[2] == 'model request interrupted' and case[4] is None):
                break
            if case:
                print(
                    'Received: the hook delivered the test. Waiting: the model is still scoring it. No need to send the test again.'
                )
            else:
                print('Delivery pending: no matching case.')
            if not _confirm('Keep waiting?'):
                print('Verification pending. Retry setup after the prompt or scoring finishes.')
                return 1
        if case[2] == 'duplicate':
            print('Multiple matching cases; retry setup for a fresh probe.')
            state['failed'] = True
            _write(state_path, state)
            return 1
        print(f'Captured case {case[0]}.')
        if case[4] is None:
            print('Received: the hook delivered the test. Waiting: the model is still scoring it.')
            print('Prediction pending. No need to send the test again.')
            print('Next action: retry setup after scoring finishes.')
            return 1
        if not case[1] or case[2] or case[3] != 'abstain':
            print('Prediction failed or was not scored. Retry setup for a fresh probe.')
            state['failed'] = True
            _write(state_path, state)
            return 1
        print('Scored prediction available (abstain).')
        if not _finish(conn, cfg, host, path, url, codex, project, state, case[0]):
            return 1
        trust = conn.execute(
            'select trust_id from approval_projects where host=%s and common_dir=%s and remote=%s',
            (host, project.common_dir, project.remote),
        ).fetchone()
        assert trust is not None
        state['completed'] = case[0]
        state['trust_id'] = str(trust[0])
        _write(state_path, state)
        print('Observation ready in observe mode; click proof and live mode unavailable.')
        print('Scoring does not prove a human approved the request.')
        return 0
