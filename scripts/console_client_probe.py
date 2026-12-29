"""Run the installed console adapters against synthetic model responses on loopback."""

import os
import runpy
import signal
import socket
import sys
import tempfile
import threading
from contextlib import chdir
from http.server import ThreadingHTTPServer
from pathlib import Path

from console_probe import ANSWER, GOAL, QUESTION, RESUME, Peer


class Model(Peer):
    def event(self, kind, **data):
        if kind == 'content_block_start' and data['content_block'].get('type') == 'tool_use':
            data['content_block']['name'] = 'mcp__owner__ask_owner'
        super().event(kind, **data)


class Owner:
    def __init__(self):
        self.goals = iter([GOAL, RESUME, None])
        self.events = []

    def ready(self, session):
        assert session
        self.events.append('ready')

    def take(self):
        return next(self.goals)

    def started(self):
        self.events.append('received')

    def ask(self, text, **kwargs):
        assert text == QUESTION
        Path('asked').touch()
        self.events.append('asked')
        return ANSWER

    def idle(self):
        self.events.append('idle')

    def update(self, text):
        pass

    def close(self):
        pass


def main(kind, mode):
    if not __debug__ or [name for _, name in socket.if_nameindex()] != ['lo'] or not Path('/proc/self/ns/net').exists():
        raise SystemExit('Requires isolated loopback')
    run = runpy.run_path(str(Path(__file__).resolve().parents[1] / 'src/brain_dongle/console/client.py'))['run_client']
    signal.alarm(45)
    with (
        tempfile.TemporaryDirectory(dir='/tmp') as home,
        chdir(home),
        ThreadingHTTPServer(('127.0.0.1', 0), Model) as peer,
    ):
        url = f'http://127.0.0.1:{peer.server_port}'
        path = os.environ['PATH']
        os.environ.clear()
        os.environ.update(HOME=home, CODEX_HOME=home, PATH=path, LANG='C.UTF-8')
        if kind == 'Claude':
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
        owner = Owner()
        try:
            run(kind, mode, owner)
            assert Path('answered').exists() and Path('resumed').exists()
            assert owner.events == ['ready', 'received', 'asked', 'received', 'idle', 'received', 'idle'], owner.events
        finally:
            peer.shutdown()
    print(kind, mode, 'received a goal, accepted one answer and resumed the same session.')


if __name__ == '__main__':
    main(*sys.argv[1:])
