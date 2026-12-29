"""Fixed, isolated client setup and RPC over an already pinned SSH connection."""

import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import pwd
import stat
import sys
import tempfile
import time
from pathlib import Path

FILES = ('bridge.py', 'client.py')
CHANGED = {'status': 'changed'}
SCOPE = ('company', 'user', 'alias', 'host', 'host_id', 'port')


def owned(path):
    info = path.lstat()
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and not info.st_mode & 0o077 and info.st_nlink == 1


def handle(request):
    target = request['target']
    op = request['op']
    if not (
        type(request.get('deadline')) in (float, int)
        and time.time() < request['deadline'] < math.inf
        and type(target.get('port')) is int
        and 0 < target['port'] < 65536
        and all(
            isinstance(target.get(k), str) and target[k].isprintable() and target[k].strip()
            for k in SCOPE
            if k != 'port'
        )
        and pwd.getpwuid(os.getuid()).pw_name == target['user']
    ):
        return CHANGED
    folder = Path.home() / '.local/share/brain-dongle/console'
    if folder.resolve() != folder:
        return CHANGED
    if op == 'install':
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not folder.exists() and op == 'uninstall':
        return {'status': 'ok'}
    if not folder.is_dir() or folder.stat().st_uid != os.getuid() or folder.stat().st_mode & 0o077:
        return CHANGED
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX if op in ('install', 'uninstall') else fcntl.LOCK_SH)
        return process(folder, request)
    finally:
        os.close(fd)


def _write(path, body):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        try:
            stream.write(body)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(stream.name, path)
        finally:
            Path(stream.name).unlink(missing_ok=True)


def _hashes(files):
    return {name: hashlib.sha256(body).hexdigest() for name, body in files.items()}


def process(folder, request):
    if time.time() >= request['deadline']:
        return CHANGED
    op = request['op']
    grant = folder / 'grant.json'
    for name in (*FILES, 'grant.json'):
        path = folder / name
        if path.is_symlink() or (path.exists() and not owned(path)):
            return CHANGED
    scope = {k: request['target'][k] for k in SCOPE}
    previous = json.loads(grant.read_text()) if grant.exists() else {}
    if grant.exists() and any(previous.get(k) != v for k, v in scope.items()):
        return CHANGED
    files = {name: (folder / name).read_bytes() for name in FILES if (folder / name).exists()}
    hashes = _hashes(files)
    # Only versions from our prior installation or its unfinished upgrade are ours.
    for name, value in hashes.items():
        if value not in (previous.get('hashes', {}).get(name), previous.get('pending', {}).get(name)):
            return CHANGED
    if op in ('install', 'uninstall'):
        if set(request['sources']) != set(FILES):
            return CHANGED
        if op == 'uninstall':
            for name in FILES:
                (folder / name).unlink(missing_ok=True)
            grant.unlink(missing_ok=True)
            return {'status': 'ok'}
        if not all(type(request.get(flag)) is bool for flag in ('questions', 'updates')):
            return CHANGED
        sources = {name: request['sources'][name].encode() for name in FILES}
        desired = _hashes(sources)
        values = {
            **scope,
            'expires': request['deadline'],
            'questions': request['questions'],
            'updates': request['updates'],
            'hashes': desired,
        }
        if hashes != desired:
            # Disable access while changing the pair. A retry recognizes either whole file.
            pending = {**scope, 'expires': 0, 'hashes': hashes, 'pending': desired}
            _write(grant, json.dumps(pending).encode())
            for name in FILES:
                if hashes.get(name) != desired[name]:
                    _write(folder / name, sources[name])
        if previous != values or hashes != desired:
            _write(grant, json.dumps(values).encode())
        return {'status': 'ok'}
    if (
        op not in ('clients', 'deliver_connected', 'check_receipt')
        or set(files) != set(FILES)
        or not time.time() < previous.get('expires', 0) < math.inf
        or hashes != previous.get('hashes')
        or hashes != request.get('hashes')
    ):
        return CHANGED
    if op == 'clients':
        for flag in ('questions', 'updates'):
            request[flag] = request.get(flag) is True and previous.get(flag) is True

    # Run exactly the verified bytes, never a cached Python file or a second path read.
    class Verified(importlib.machinery.SourceFileLoader):
        def get_code(self, fullname):
            return self.source_to_code(files['bridge.py'], self.path)

    loader = Verified('local_bridge', str(folder / 'bridge.py'))
    spec = importlib.util.spec_from_loader('local_bridge', loader)
    if spec is None:
        raise ImportError('Missing installation')
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module.exchange(request)


if __name__ == '__main__':
    try:
        os.umask(0o077)
        print(json.dumps(handle(json.load(sys.stdin))))
    except (ValueError, OSError, RecursionError, KeyError, TypeError, ImportError, AttributeError):
        print('{"status":"unknown"}')
