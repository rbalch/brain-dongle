"""Check both installed clients and receipts in a disposable network namespace."""

import hashlib
import os
import pwd
import runpy
import signal
import socket
import subprocess
import sys
import threading
import time
from contextlib import chdir
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from console_client_probe import ANSWER, GOAL, QUESTION, RESUME, Model


def main():
    if (
        not __debug__
        or len(sys.argv) != 2
        or sys.argv[1] not in ('work', 'plan')
        or [name for _, name in socket.if_nameindex()] != ['lo']
        or not Path('/proc/self/ns/net').exists()
        or any(line.split()[0] != 'lo' for line in Path('/proc/net/route').read_text().splitlines()[1:])
    ):
        raise SystemExit('Requires isolated loopback and plan or work')
    signal.alarm(60)
    for agent in ('Codex', 'Claude'):
        check_client(agent)


def check_client(agent):
    path = os.environ['PATH']
    folder = Path(__file__).resolve().parents[1] / 'src/brain_dongle/console'
    sources = {name: (folder / name).read_text() for name in ('bridge.py', 'client.py')}
    handle = runpy.run_path(str(folder / 'install.py'))['handle']
    with TemporaryDirectory(dir='/tmp') as home, chdir(home), ThreadingHTTPServer(('127.0.0.1', 0), Model) as peer:
        url = f'http://127.0.0.1:{peer.server_port}'
        os.environ.clear()
        os.environ.update(HOME=home, CODEX_HOME=home, PATH=path, LANG='C.UTF-8', HERDR_PANE_ID='w1:p1')
        if agent == 'Claude':
            os.environ.update(
                CLAUDE_CONFIG_DIR=home,
                ANTHROPIC_API_KEY='synthetic',
                ANTHROPIC_BASE_URL=url,
                CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
            )
        else:
            Path('config.toml').write_text(f"""model_provider = "fixture"
    model = "gpt-5.4"
    [model_providers.fixture]
    name = "Fixture"
    base_url = "{url}/v1"
    wire_api = "responses"
    """)
        checkout = Path(home) / 'project'
        checkout.mkdir()
        os.chdir(checkout)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        target = {
            'alias': 'work',
            'host': 'work.invalid',
            'host_id': 'ssh-ed25519 ' + 'A' * 68,
            'port': 22,
            'company': 'acme',
            'user': pwd.getpwuid(os.getuid()).pw_name,
        }
        request = {
            'op': 'install',
            'target': target,
            'deadline': time.time() + 50,
            'sources': sources,
            'questions': True,
            'updates': True,
        }
        assert handle(request) == {'status': 'ok'}
        options = {
            'target': target,
            'deadline': time.time() + 40,
            'hashes': {k: hashlib.sha256(v.encode()).hexdigest() for k, v in sources.items()},
        }

        def state(name):
            for _ in range(250):
                data = handle(options | {'op': 'clients', 'questions': True, 'updates': True})
                if data.get('clients', []) and data['clients'][0]['state'] == name:
                    return data['clients'][0]
                if client.poll() is not None:
                    raise ValueError('exited')
                time.sleep(0.05)
            raise ValueError(name)

        def send(row, kind, text):
            dest = target | row
            if 'prompt' in dest:
                prompt = dest.pop('prompt')
                assert prompt['text'] == QUESTION
                Path('asked').touch()
                dest['question'] = prompt['question']
            msg = options | {
                'op': 'deliver_connected',
                'target': dest,
                'kind': kind,
                'revision': 1,
                'request_id': str(uuid4()),
                'text': text,
            }
            result = handle(msg)
            print(agent, kind, result.get('status'), flush=True)
            assert result == {'status': 'received'}
            msg.pop('text')
            assert handle(msg | {'op': 'check_receipt'}) == result

        with subprocess.Popen(
            [sys.executable, '-I', str(Path(home) / '.local/share/brain-dongle/console/bridge.py'), agent, sys.argv[1]],
            stdin=subprocess.DEVNULL,
        ) as client:
            try:
                first = state('idle')
                send(first, 'assignment', GOAL)
                send(state('waiting'), 'answer', ANSWER)
                assert state('idle')['session'] == first['session']
                send(first, 'assignment', RESUME)
                assert state('idle')['session'] == first['session']
                assert Path('answered').exists() and Path('resumed').exists()
                assert handle(request | {'op': 'uninstall'}) == {'status': 'ok'}
                assert client.wait(timeout=6) == 0
            finally:
                if client.poll() is None:
                    client.terminate()
                peer.shutdown()


if __name__ == '__main__':
    main()
