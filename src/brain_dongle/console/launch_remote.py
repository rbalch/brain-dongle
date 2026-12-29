"""One checked Herdr change per SSH call. No goal, shell input or client secrets."""

import fcntl
import hashlib
import json
import math
import os
import pwd
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from uuid import UUID, uuid4

# Match the recognizable credentials filtered by training_sets. This file runs alone on the box.
_CREDENTIAL = re.compile(
    r'\bbearer\s+[^\s"\x27,;]{6,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
    r'|\b(?:gh[pousr]_|github_pat_|xox[baprs]-|sk-(?:proj-)?)[A-Za-z0-9_-]{12,}'
    r'|\b(?:password|api[_ -]?key|access[_ -]?token|client[_ -]?secret|secret)'
    r'\s*[:=]\s*["\x27]?[^\s"\x27,;]{8,}'
    r'|[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/@]+@',
    re.IGNORECASE,
)
NAME = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,254}')
CHANGED = {'status': 'changed'}


def _allowed(request):
    target = request['target']
    folder = Path.home() / '.local/share/brain-dongle/console'
    if folder.resolve(strict=True) != folder or pwd.getpwuid(os.getuid()).pw_name != target['user']:
        raise ValueError('wrong login')
    for path in [folder, folder / 'grant.json', folder / 'bridge.py', folder / 'client.py']:
        info = path.lstat()
        if (
            info.st_uid != os.getuid()
            or info.st_mode & 0o077
            or (path != folder and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1))
        ):
            raise ValueError('unsafe installation')
    grant = json.loads((folder / 'grant.json').read_text())
    hashes = {name: hashlib.sha256((folder / name).read_bytes()).hexdigest() for name in ('bridge.py', 'client.py')}
    if (
        not time.time() < request['deadline'] <= grant['expires'] < math.inf
        or any(grant[key] != target[key] for key in ('alias', 'user', 'host', 'host_id', 'port', 'company'))
        or hashes != grant['hashes']
        or hashes != request['hashes']
    ):
        raise ValueError('grant or installation changed')
    return folder


def _tool(name, root):
    tool = shutil.which(name)
    if not tool or not os.path.isabs(tool) or Path(tool).resolve().is_relative_to(root):
        raise FileNotFoundError(name)
    return tool


def _run(*args, env=None):
    return subprocess.run(
        args,
        cwd=Path.home(),
        env=env,
        check=True,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
        timeout=4,
    ).stdout.rstrip('\n')


def _git(root, *args):
    env = {
        'PATH': os.environ['PATH'],
        'GIT_CONFIG_GLOBAL': os.devnull,
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_NO_LAZY_FETCH': '1',
    }
    program = shutil.which('git')
    if not program or not os.path.isabs(program) or Path(program).resolve().is_relative_to(root):
        raise ValueError('unsafe git')
    return _run(
        program, '-C', str(root), '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', *args, env=env
    )


def _verify(root):
    if len(str(root)) > 1024 or not str(root).isprintable() or _CREDENTIAL.search(str(root)):
        raise ValueError('unsafe checkout name')
    if not root.is_absolute() or root.resolve(strict=True) != root or not NAME.fullmatch(root.name):
        raise ValueError('invalid path')
    meta = (root / '.git').lstat()
    if (
        not (stat.S_ISDIR(meta.st_mode) or stat.S_ISREG(meta.st_mode))
        or _git(root, 'rev-parse', '--show-toplevel') != str(root)
        or not os.path.samestat(meta, (root / '.git').lstat())
    ):
        raise ValueError('invalid checkout')


def _folder(value):
    path = Path(value) if value is not None else Path.home() / 'code'
    if not path.is_absolute() or path.resolve(strict=True) != path:
        raise ValueError('invalid code folder')
    return path


def _lookup(request):
    name = request['project']
    if not NAME.fullmatch(name):
        raise ValueError('invalid project')
    paths = []
    for path in _folder(request['folder']).iterdir():
        if name.casefold() not in path.name.casefold() or not NAME.fullmatch(path.name):
            continue
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            raise ValueError('link')
        if not stat.S_ISDIR(mode):
            continue
        try:
            (path / '.git').lstat()
        except FileNotFoundError:
            continue
        _verify(path)
        paths.append(str(path))
    return {'status': 'ok', 'paths': sorted(paths)}


def _status():
    if os.getenv('HERDR_SESSION', 'default') != 'default':
        raise ValueError('unapproved session')
    sessions = json.loads(_run('herdr', 'session', 'list', '--json'))['sessions']
    (entry,) = [s for s in sessions if s['default'] is True and s['name'] == 'default']
    status = json.loads(_run('herdr', 'status', 'server', '--json'))
    path = Path(entry['session_dir']) / 'herdr.sock'
    if (
        not path.is_absolute()
        or path.resolve() != path
        or entry['socket_path'] != str(path)
        or status['socket'] != str(path)
        or status['running'] is not entry['running']
    ):
        raise ValueError('session changed')
    return path, status


def _session():
    path, status = _status()
    info = path.lstat()
    if (
        status['status'] != 'running'
        or status['running'] is not True
        or status['compatible'] is not True
        or status['protocol'] != 20
        or status['version'] != '0.8.2'
        or not stat.S_ISSOCK(info.st_mode)
        or info.st_uid != os.getuid()
    ):
        raise ValueError('unverified session')
    return str(path), f'{info.st_dev}:{info.st_ino}:{info.st_ctime_ns}'


def _boot(request):
    path, status = _status()
    if (
        status['status'] != 'not_running'
        or status['running'] is not False
        or status['restart_needed'] is not False
        or any(status[field] is not None for field in ('session', 'version', 'protocol', 'capabilities', 'compatible'))
        or _run('herdr', '--version') != 'herdr 0.8.2'
        or 'herdr' in _run('ps', '-U', str(os.getuid()), '-o', 'comm=').split()
        or (
            path.parent.exists()
            and any(
                p.name not in ('agent-detection', 'herdr-server.log', '.plugins.lock') for p in path.parent.iterdir()
            )
        )
    ):
        return CHANGED
    _allowed(request)
    server = subprocess.Popen(
        ['herdr', 'server'],
        start_new_session=True,
        cwd=Path.home(),
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    for _ in range(20):
        time.sleep(0.1)
        if server.poll() is not None:
            break
        if path.is_socket():
            _session()
            return {'status': 'ok'}
    return {'status': 'unknown'}


def _rpc(address, method, **params):
    uid = str(uuid4())
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(3)
        sock.connect(address)
        sock.sendall(json.dumps({'id': uid, 'method': method, 'params': params}).encode() + b'\n')
        with sock.makefile('rb') as stream:
            response = json.loads(stream.readline(8 * 1024 * 1024))
    if response['id'] != uid or response.get('error'):
        raise ValueError('Herdr request failed')
    return response['result']


def _save(path, state):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        try:
            temp.write(json.dumps(state).encode())
            temp.flush()
            os.fsync(temp.fileno())
            os.replace(temp.name, path)
        finally:
            Path(temp.name).unlink(missing_ok=True)


def _watch(root, progress):
    if progress is True:
        try:
            common = Path(_git(root, 'rev-parse', '--path-format=absolute', '--git-common-dir'))
            db = common / 'seshat/tasks.sqlite3'
            if db.resolve(strict=True) == db and db.is_file():
                return [_tool('seshat', root), 'watch']
        except (OSError, subprocess.SubprocessError):
            pass
    return [sys.executable, '-I', '-c', 'input("Seshat is unavailable or disabled. Press Enter to close.")']


def _matches(snapshot, root, state):
    if snapshot['protocol'] != 20:
        return False
    workspaces = set()
    panes = {}
    for pane in snapshot['panes']:
        cwd = Path(pane.get('foreground_cwd') or pane['cwd'])
        if cwd.is_relative_to(root) and _git(cwd, 'rev-parse', '--show-toplevel') == str(root):
            workspaces.add(pane['workspace_id'])
            panes[pane['pane_id']] = pane
    expected = {state['workspace']} if state['workspace'] else set()
    if workspaces != expected:
        return False
    for tab in state['tabs'].values():
        pane = panes.get(tab['pane'])
        if not pane or pane['tab_id'] != tab['id'] or pane['terminal_id'] != tab['terminal']:
            return False
    planner = state['tabs'].get('Planner', {}).get('pane')
    return all(p.get('agent') is None or p['pane_id'] == planner for p in panes.values()) and all(
        a['pane_id'] not in panes or a['pane_id'] == planner for a in snapshot['agents']
    )


def _apply(request, folder):
    plan = request['plan']
    root = Path(plan['checkout'])
    _verify(root)
    client = plan['client']
    if client not in ('Claude', 'Codex'):
        return CHANGED
    fresh = plan['workspace'] is None
    if fresh and root.parent != _folder(plan['folder']):
        return CHANGED
    try:
        _tool(client.lower(), root)
    except FileNotFoundError:
        return {'status': 'configure'}
    address, instance = _session()
    git = {'branch': _git(root, 'branch', '--show-current'), 'head': _git(root, 'rev-parse', '--verify', 'HEAD')}
    if len(git['branch']) > 255 or not git['branch'].isprintable() or _CREDENTIAL.search(git['branch']):
        return CHANGED
    if any(plan.get(k, v) != v for k, v in git.items()):
        return CHANGED
    uid = str(UUID(request['request_id']))
    path = folder / ('.start-' + hashlib.sha256(str(root).encode()).hexdigest())
    digest = hashlib.sha256(
        json.dumps([plan, request['target'], request['deadline'], git], sort_keys=True).encode()
    ).hexdigest()
    state: dict = json.loads(path.read_text()) if path.exists() else {}
    snapshot = _rpc(address, 'session.snapshot')['snapshot']
    if state.get('pending') and state.get('instance') == instance:
        # A lost RPC reply leaves no proof of who created a new tab. Leave
        # every surviving workspace alone, even when its name looks right.
        if (
            not fresh
            or any(w['workspace_id'] == state['workspace'] for w in snapshot['workspaces'])
            or not _matches(snapshot, root, {'workspace': None, 'tabs': {}})
        ):
            return {'status': 'partial'}
        state = {}
    if state.get('request') != uid:
        state = {'request': uid, 'instance': instance, 'digest': digest, 'workspace': plan['workspace'], 'tabs': {}}
    if state.get('pending') or state['digest'] != digest or state['instance'] != instance:
        return CHANGED
    if not _matches(snapshot, root, state):
        return CHANGED
    workspace = state['workspace']
    tabs = state['tabs']
    if not workspace:
        role = 'Work'
        method = 'workspace.create'
        args = {'cwd': str(root), 'label': root.name, 'focus': False}
    elif fresh and not state.get('renamed'):
        role = 'rename'
        method = 'tab.rename'
        args = {'tab_id': tabs['Work']['id'], 'label': 'Work'}
    elif 'Planner' not in tabs or (fresh and 'Seshat' in tabs and 'Watch' not in tabs):
        role = 'Planner' if 'Planner' not in tabs else 'Watch'
        method = 'layout.apply'
        command = (
            [sys.executable, '-I', str(folder / 'bridge.py'), client, 'plan']
            if role == 'Planner'
            else _watch(root, plan['progress'])
        )
        args = {
            'workspace_id': workspace,
            'focus': False,
            'tab_label': role,
            'root': {'type': 'pane', 'cwd': str(root), 'command': command},
        }
        if role == 'Planner':
            args['root']['env'] = {'BDONGLE_LAUNCH_ID': uid}
    elif fresh and 'Seshat' not in tabs:
        role = 'Seshat'
        method = 'tab.create'
        args = {'workspace_id': workspace, 'cwd': str(root), 'label': role, 'focus': False}
    else:
        return {
            'status': 'ready',
            'workspace': workspace,
            'pane': tabs['Planner']['pane'],
            'tabs': [tab['id'] for tab in tabs.values()],
            **git,
        }

    _allowed(request)
    if _session() != (address, instance):
        return CHANGED
    state['pending'] = role
    _save(path, state)
    result = _rpc(address, method, **args)
    if method == 'tab.rename':
        state['renamed'] = True
    else:
        tab = result['layout'] if method == 'layout.apply' else result['tab']
        pane = tab['root'] if method == 'layout.apply' else result['root_pane']
        if not workspace:
            state['workspace'] = result['workspace']['workspace_id']
        (live,) = [
            p
            for p in _rpc(address, 'session.snapshot')['snapshot']['panes']
            if p['pane_id'] == pane['pane_id']
            and p['tab_id'] == tab['tab_id']
            and p['workspace_id'] == state['workspace']
        ]
        tabs[role] = {'id': tab['tab_id'], 'pane': live['pane_id'], 'terminal': live['terminal_id']}
    del state['pending']
    _save(path, state)
    return {'status': 'more'}


def launch(request):
    folder = _allowed(request)
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        _allowed(request)
        action = request['action']
        if action == 'lookup':
            return _lookup(request)
        if action == 'boot':
            return _boot(request)
        if action == 'apply':
            return _apply(request, folder)
        return CHANGED
    finally:
        os.close(fd)


if __name__ == '__main__':
    try:
        os.umask(0o077)
        print(json.dumps(launch(json.load(sys.stdin))))
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, RecursionError, AttributeError):
        print('{"status":"unknown"}')
