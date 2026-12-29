"""A private, process-local mailbox for one explicitly connected client."""

import hashlib
import importlib.machinery
import importlib.util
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
import threading
import time
from contextlib import closing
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
ACK_TIMEOUT = 7
QUESTION_TIMEOUT = 600
ERRORS = (OSError, ValueError, TypeError, AttributeError, KeyError, RecursionError)
SCOPE = ('company', 'user', 'alias', 'host', 'host_id', 'port')
BOUND = ('agent', 'session', 'connection', 'worktree', 'herdr_session', 'mode', 'pane_id')


def _future(timestamp):
    return type(timestamp) in (float, int) and time.time() < timestamp < math.inf


def _uuid(value):
    return isinstance(value, str) and bool(re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}', value))


def _text(value, limit=4000):
    return (
        isinstance(value, str)
        and 0 < len(value) <= limit
        and bool(value.strip())
        and value.replace('\n', ' ').isprintable()
        and not _CREDENTIAL.search(value)
    )


def _directory():
    return Path.home() / '.local/share/brain-dongle/console'


def _private(path, kind):
    info = path.lstat()
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('unsafe console permissions')


def _grant():
    folder = _directory()
    if folder.resolve() != folder:
        raise ValueError('invalid grant directory')
    _private(folder, stat.S_ISDIR)
    grant = folder / 'grant.json'
    _private(grant, stat.S_ISREG)
    data = json.loads(grant.read_text())
    if (
        not all(_text(data.get(k), 4096) for k in SCOPE if k != 'port')
        or type(data.get('port')) is not int
        or not 0 < data['port'] < 65536
        or pwd.getpwuid(os.getuid()).pw_name != data['user']
        or not _future(data['expires'])
    ):
        raise ValueError('missing or expired console permission')
    return data


def _allowed(request, grant):
    target = request['target']
    return (
        _future(request['deadline'])
        and type(target.get('port')) is int
        and all(target.get(k) == grant[k] for k in SCOPE)
    )


def _checkout_path(value):
    return _text(value, 1024) and value.isprintable() and value.startswith('/')


def _checkout_matches(target):
    """Recheck supplied Git facts without inheriting another checkout or using repo tools."""
    if 'branch' not in target and 'head' not in target:
        return True
    root = target['worktree']
    try:
        path = os.pathsep.join(
            p for p in os.get_exec_path() if os.path.isabs(p) and not Path(p).resolve().is_relative_to(root)
        )
        program = shutil.which('git', path=path)
        if not program or Path(program).resolve().is_relative_to(root):
            return False
        env = {
            'PATH': path,
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_OPTIONAL_LOCKS': '0',
            'GIT_TERMINAL_PROMPT': '0',
            'GIT_NO_LAZY_FETCH': '1',
        }

        def git(*args):
            return subprocess.run(
                [program, '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=' + os.devnull, *args],
                cwd=root,
                env=env,
                stdin=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                timeout=1,
                check=True,
                text=True,
            ).stdout.removesuffix('\n')

        return (
            git('rev-parse', '--show-toplevel') == root
            and ('branch' not in target or git('branch', '--show-current') == target['branch'])
            and ('head' not in target or git('rev-parse', '--verify', 'HEAD') == target['head'])
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _read(sock):
    with sock.makefile('rb') as stream:
        line = stream.readline(65537)
    if not line.endswith(b'\n') or len(line) > 65536:
        raise ValueError('invalid local request')
    return json.loads(line)


def _send(sock, data):
    sock.sendall(json.dumps(data).encode() + b'\n')


def _contact(path, request):
    _private(path, stat.S_ISSOCK)
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(ACK_TIMEOUT + 2)
        sock.connect(str(path))
        _send(sock, request)
        return _read(sock)


def _socket(connection):
    if not _uuid(connection):
        raise ValueError('missing connection')
    return _directory() / (UUID(connection).hex + '.sock')


def exchange(request):
    """Entry point for the verified SSH helper. Do not send text to other sessions."""
    try:
        if not _allowed(request, _grant()):
            return {'status': 'changed'}
        if request['op'] == 'clients':
            rows = []
            for path in _directory().glob('*.sock'):
                if not re.fullmatch('[0-9a-f]{32}[.]sock', path.name):
                    continue
                try:
                    response = _contact(path, request)
                except (FileNotFoundError, ConnectionRefusedError):
                    continue
                if response['status'] == 'ok' and _checkout_path(response['client']['worktree']):
                    rows.append(response['client'])
                if len(rows) > 256:
                    return {'status': 'unknown'}
            if _allowed(request, _grant()):
                return {'status': 'ok', 'clients': rows}
        elif request['op'] in ('deliver_connected', 'check_receipt'):
            return _contact(_socket(request['target']['connection']), request)
    except OSError:
        return {'status': 'unknown'}
    except ERRORS:
        pass
    return {'status': 'changed'}


class Bridge:
    def __init__(self, kind, mode):
        self.grant = _grant()
        pane = os.environ.get('HERDR_PANE_ID', '')
        root = os.getcwd()
        if (
            not _checkout_path(root)
            or kind not in ('Claude', 'Codex')
            or mode not in ('work', 'plan')
            or os.environ.get('HERDR_SESSION', 'default') != 'default'
            or not re.fullmatch(r'w[0-9]+:p[0-9]+', pane)
        ):
            raise ValueError('expected a Herdr client')
        self.info = {
            'connection': str(uuid4()),
            'agent': kind,
            'mode': mode,
            'worktree': root,
            'pane_id': pane,
            'herdr_session': 'default',
            'state': 'idle',
        }
        launch_id = os.environ.pop('BDONGLE_LAUNCH_ID', None)
        if launch_id and _uuid(launch_id):
            self.info['launch_id'] = launch_id
        self.path = _socket(self.info['connection'])
        self.lock = threading.Condition()
        self.closed = False
        self.receipts = {}
        self.active_assignment = None
        self.pending = None
        self.payload = None
        self.prompt: dict | None = None
        self.listener = None
        self.owned = None

    def ready(self, session_id):
        if 'session' in self.info or not _uuid(session_id) or not self._active():
            raise ValueError('invalid session')
        self.info['session'] = session_id
        self.listener = socket.socket(socket.AF_UNIX)
        self.listener.bind(str(self.path))
        self.owned = self.path.lstat()
        self.path.chmod(0o600)
        self.listener.listen(8)
        self.listener.settimeout(1)
        threading.Thread(target=self._serve, daemon=True).start()
        if sys.stdin.isatty() and sys.stdout.isatty():
            print('Connected. Billing unverified. Type show to see the current question.', flush=True)
            threading.Thread(target=self._terminal, daemon=True).start()

    def _active(self):
        try:
            return not self.closed and self.grant == _grant() and os.getcwd() == self.info['worktree']
        except ERRORS:
            return False

    def close(self):
        with self.lock:
            self.closed = True
            self.payload = self.prompt = None
            self.lock.notify_all()
            if self.listener:
                self.listener.close()
                try:
                    if self.owned and os.path.samestat(self.owned, self.path.lstat()):
                        self.path.unlink()
                except FileNotFoundError:
                    pass

    def _serve(self):
        assert self.listener
        while not self.closed:
            try:
                conn, _ = self.listener.accept()
            except TimeoutError:
                if not self._active():
                    self.close()
                continue
            except OSError:
                break
            threading.Thread(target=self._reply, args=(conn,), daemon=True).start()

    def _reply(self, conn):
        with closing(conn):
            try:
                conn.settimeout(3)
                request = _read(conn)
                with self.lock:
                    response = self._handle(request)
                _send(conn, response)
            except ERRORS:
                return

    def _handle(self, request):
        changed = {'status': 'changed'}
        if not self._active() or not _allowed(request, self.grant):
            return changed
        if request['op'] == 'clients':
            row = self.info.copy()
            if request.get('updates') is not True or self.grant.get('updates') is not True:
                row.pop('update', None)
                row.pop('updated', None)
            if (
                self.grant.get('questions') is True
                and request.get('questions') is True
                and self.prompt
                and _future(self.prompt['deadline'])
            ):
                row['prompt'] = self.prompt.copy()
            return {'status': 'ok', 'client': row}

        target = request['target']
        if not all(target.get(k) == self.info[k] for k in BOUND):
            return changed
        key = request.get('request_id')
        kind = request.get('kind')
        revision = request.get('revision')
        if not isinstance(key, str) or not _uuid(key) or type(revision) is not int or revision != 1:
            return changed
        binding = (kind, revision, target.get('question'))
        record = self.receipts.get(key)
        if request['op'] == 'check_receipt':
            if not record:
                return {'status': 'unknown'}
            return {'status': record['status']} if binding == record['binding'] else changed

        text = request.get('text')
        if request['op'] != 'deliver_connected' or not _text(text):
            return changed
        digest = hashlib.sha256(text.encode()).digest()
        if record:
            if binding != record['binding'] or digest != record['digest']:
                return changed
            return {'status': record['status']}
        if self.pending or self.payload is not None or not _checkout_matches(target):
            return changed
        if kind in ('assignment', 'handoff'):
            if self.info['state'] != 'idle' or 'question' in target:
                return changed
            self.active_assignment = key
            self.info.pop('update', None)
            self.info.pop('updated', None)
        elif self.grant.get('questions') is not True or not self._matches(target.get('question'), kind, text):
            return changed

        record = {'status': 'unknown', 'binding': binding, 'digest': digest}
        self.receipts[key] = record
        self.pending = key
        self._queue(text, request['deadline'], target)
        self.lock.wait_for(lambda: self.pending != key or self.closed, timeout=ACK_TIMEOUT)
        return {'status': record['status']}

    def _matches(self, question, kind, text):
        prompt = self.prompt
        return (
            prompt
            and question == prompt['question']
            and kind == prompt['kind']
            and _future(prompt['deadline'])
            and (prompt['free_reply'] or text in prompt['choices'])
        )

    def _queue(self, text, deadline, target=None):
        if self.prompt:
            deadline = min(deadline, self.prompt['deadline'])
        self.payload = (text, deadline, target)
        self.prompt = None
        self.info['state'] = 'working'
        self.lock.notify_all()

    def _consume(self, until):
        while self._active() and _future(until):
            if self.payload:
                text, deadline, target = self.payload
                self.payload = None
                # A busy client may not have consumed the queued goal yet.
                if target is not None and not _checkout_matches(target):
                    self.receipts[self.pending]['status'] = 'changed'
                    self.pending = None
                    self.lock.notify_all()
                    return None
                return text if self._active() and _future(deadline) else None
            self.lock.wait(timeout=min(1, max(0, until - time.time())))
        self.prompt = None
        return None

    def take(self):
        with self.lock:
            return self._consume(self.grant['expires'])

    def started(self):
        """Only the client adapter may confirm a matching turn or tool receipt."""
        with self.lock:
            if self.pending and self.payload is None and self._active():
                self.receipts[self.pending]['status'] = 'received'
                self.pending = None
                self.lock.notify_all()

    def idle(self):
        with self.lock:
            self.active_assignment = None
            self.info['state'] = 'idle'
            self.pending = None
            self.lock.notify_all()

    def update(self, text):
        with self.lock:
            if _text(text, 500):
                self.info['update'] = text
                self.info['updated'] = time.time()

    def ask(self, text, *, choices=(), free_reply=True, kind='answer'):
        if not (
            _text(text)
            and kind in ('answer', 'feedback')
            and type(free_reply) is bool
            and isinstance(choices, (tuple, list))
            and len(choices) <= 12
            and (free_reply or choices)
            and all(_text(c, 256) for c in choices)
        ):
            return None
        with self.lock:
            if self.prompt or self.payload or self.pending or not self._active():
                return None
            until = min(self.grant['expires'], time.time() + QUESTION_TIMEOUT)
            self.prompt = {
                'question': str(uuid4()),
                'revision': 1,
                'text': text,
                'kind': kind,
                'choices': list(choices),
                'free_reply': free_reply,
                'deadline': until,
            }
            if self.active_assignment and kind == 'feedback':
                self.prompt['assignment'] = self.active_assignment
            self.info['state'] = 'waiting'
            self._show()
            return self._consume(until)

    def local_answer(self, question, text):
        with self.lock:
            if not (
                self._active() and self.prompt and _text(text) and self._matches(question, self.prompt['kind'], text)
            ):
                return False
            self._queue(text, self.prompt['deadline'])
            return True

    def _show(self):
        if self.prompt and sys.stdout.isatty():
            print(self.prompt['text'], *self.prompt['choices'], sep='\n')
            print('Reply with', self.prompt['question'], 'followed by a space and your answer.', flush=True)

    def _terminal(self):
        # Keep a blocking terminal read separate from Python's stdin lock on exit.
        with os.fdopen(os.dup(sys.stdin.fileno())) as tty:
            self._read_terminal(tty)

    def _read_terminal(self, tty):
        for line in tty:
            if self.closed:
                return
            key, _, text = line.rstrip('\n').partition(' ')
            if key == 'show':
                with self.lock:
                    self._show()
            elif not self.local_answer(key, text):
                print('No matching question or choice.', flush=True)


def main():
    if len(sys.argv) != 3:
        raise SystemExit('Expected Claude or Codex and plan or work')
    kind, mode = sys.argv[1:]
    with closing(Bridge(kind, mode)) as bridge:
        folder = Path(__file__).resolve().parent
        if folder != _directory():
            raise SystemExit('Unexpected client installation')
        paths = [folder / 'bridge.py', folder / 'client.py']
        for path in paths:
            _private(path, stat.S_ISREG)
        files = {path.name: path.read_bytes() for path in paths}
        if {k: hashlib.sha256(v).hexdigest() for k, v in files.items()} != bridge.grant.get('hashes'):
            raise SystemExit('Client files changed. Review setup.')

        class Verified(importlib.machinery.SourceFileLoader):
            def get_code(self, fullname):
                return self.source_to_code(files['client.py'], self.path)

        loader = Verified('client', str(folder / 'client.py'))
        spec = importlib.util.spec_from_loader('client', loader)
        if spec is None:
            raise ImportError('Missing installation')
        module = importlib.util.module_from_spec(spec)
        loader.exec_module(module)
        return module.run_client(kind, mode, bridge)


if __name__ == '__main__':
    main()
