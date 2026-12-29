"""Exercise a real disposable Herdr server with a synthetic planner.

From the worktree, run
unshare --user --map-root-user --net sh -ec 'ip link set lo up; .venv/bin/python -B scripts/console_launch_probe.py'
"""

import hashlib
import os
import pwd
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from brain_dongle.console import install, launch_remote, remote

FAKE_CLIENT = """def run_client(kind,mode,bridge):
    assert mode=='plan' and kind=='Codex'
    bridge.ready('df0041e8-aa67-4eeb-a743-5d1abc0f1e73')
    assert bridge.take()=='Check retries'
    bridge.started()
    bridge.idle()
    bridge.take()
"""


def exercise(root):
    target = {
        'user': pwd.getpwuid(os.getuid()).pw_name,
        'company': 'demo',
        'alias': 'demo',
        'host': 'demo.invalid',
        'host_id': 'key',
        'port': 22,
    }
    source = {'bridge.py': Path(launch_remote.__file__).with_name('bridge.py').read_text(), 'client.py': FAKE_CLIENT}
    deadline = time.time() + 100
    setup = {
        'target': target,
        'op': 'install',
        'sources': source,
        'deadline': deadline,
        'questions': False,
        'updates': False,
    }
    assert install.handle(setup)['status'] == 'ok'
    plan = {'checkout': str(root), 'folder': None, 'client': 'Codex', 'workspace': None, 'progress': False}
    request = {
        'target': target,
        'deadline': deadline,
        'hashes': {n: hashlib.sha256(s.encode()).hexdigest() for n, s in source.items()},
        'action': 'apply',
        'plan': plan,
        'request_id': str(uuid4()),
    }
    for _ in range(6):
        result = launch_remote.launch(request)
    assert result['status'] == 'ready' and launch_remote.launch(request) == result
    info = remote.handle({'target': target, 'op': 'roster', 'deadline': deadline, 'labels': True})
    assert info['status'] == 'ok'
    assert [tab['label'] for tab in info['tabs']] == ['Work', 'Planner', 'Seshat', 'Watch']
    for _ in range(20):
        sessions = install.handle(request | {'op': 'clients', 'questions': False, 'updates': False})['clients']
        if sessions:
            break
        time.sleep(0.1)
    (client,) = sessions
    assert client['launch_id'] == request['request_id']
    pane = next(p for p in info['panes'] if p['pane_id'] == client['pane_id'])
    assert pane['worktree'] == client['worktree'] == str(root) and pane['head'] == result['head']
    delivery = request | {
        'op': 'deliver_connected',
        'target': target | client | pane,
        'kind': 'assignment',
        'revision': 1,
        'text': 'Check retries',
    }
    assert install.handle(delivery)['status'] == 'received'
    assert install.handle(delivery | {'op': 'check_receipt'})['status'] == 'received'
    print('Work, Planner, Seshat and Watch created once. The fake planner confirmed the assignment.')


def main():
    if [name for _, name in socket.if_nameindex()] != ['lo'] or not __debug__:
        raise SystemExit('Run in an isolated network namespace with assertions enabled.')
    with tempfile.TemporaryDirectory(dir='/tmp') as home:
        os.chdir(home)
        path = os.environ['PATH']
        os.environ.clear()
        os.environ.update(
            HOME=home,
            PATH=home + ':' + path,
            XDG_RUNTIME_DIR=home,
            XDG_CONFIG_HOME=home,
            XDG_STATE_HOME=home,
            SHELL='/bin/sh',
            TERM='xterm',
            GIT_CONFIG_NOSYSTEM='1',
        )
        fake = Path(home) / 'codex'
        fake.write_text('#!/bin/sh\nexit 1\n')
        fake.chmod(0o700)
        root = Path(home) / 'code/catalog'
        root.mkdir(parents=True)
        subprocess.run(['git', 'init', '-q', '-b', 'topic'], cwd=root, check=True)
        subprocess.run(
            [
                'git',
                '-c',
                'user.name=Demo',
                '-c',
                'user.email=demo@example.invalid',
                'commit',
                '-q',
                '--allow-empty',
                '-m',
                'demo',
            ],
            cwd=root,
            check=True,
        )
        server = subprocess.Popen(
            ['herdr', 'server'],
            start_new_session=True,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(30):
                if (Path(home) / 'herdr/herdr.sock').is_socket():
                    break
                time.sleep(0.1)
            exercise(root)
        finally:
            server.terminate()
            server.wait(timeout=3)


if __name__ == '__main__':
    main()
