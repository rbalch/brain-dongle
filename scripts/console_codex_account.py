"""Check the selected Codex workspace against two requests to a loopback peer."""

import base64
import json
import os
import signal
import socket
import subprocess
import tempfile
import threading
from contextlib import chdir
from datetime import UTC, datetime
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

from console_probe import ANSWER, GOAL, QUESTION, SCHEMA, Peer, send

EXPECTED = 'company-acme'
OTHER = 'company-north'


def profile(workspace):
    """Write synthetic claims for the local client. Only the loopback peer receives them."""
    auth = {'chatgpt_account_id': workspace, 'chatgpt_user_id': 'demo-owner', 'chatgpt_plan_type': 'team'}
    claims = {'email': 'demo@example.invalid', 'https://api.openai.com/auth': auth, 'exp': 4102444800}
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip('=')
    fixture = f'test.{payload}.test'
    tokens = {'access_token': fixture, 'id_token': fixture, 'refresh_token': 'fixture', 'account_id': workspace}
    data = {'auth_mode': 'chatgpt', 'tokens': tokens, 'last_refresh': datetime.now(UTC).isoformat()}
    Path('auth.json').write_text(json.dumps(data))


class AccountPeer(Peer):
    matched: ClassVar[list[bool]] = []

    def do_GET(self):
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(b'{"models": [], "accounts": []}')

    def codex(self, body):
        self.matched.append(self.headers.get('ChatGPT-Account-Id') == EXPECTED)
        super().codex(body)


def workspace(result):
    (active,) = [s for s in result['sessions'] if s['isActive']]
    assert active['sessionId'] == result['activeSessionId'] and active['userId'] == 'demo-owner'
    return active['selectedWorkspaceAccountId']


def probe(env):
    with subprocess.Popen(
        ['codex', 'app-server', '--stdio'],
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    ) as proc:
        try:
            assert proc.stdin and proc.stdout

            def rpc(method, number, **params):
                assert proc.stdin and proc.stdout
                send(proc.stdin, {'id': number, 'method': method, 'params': params})
                for line in proc.stdout:
                    row = json.loads(line)
                    if row.get('id') == number:
                        if 'error' in row:
                            raise RuntimeError(f'{method} failed')
                        return row['result']
                raise RuntimeError('client exited')

            rpc('initialize', 1, clientInfo={'name': 'offline', 'version': '1'}, capabilities={'experimentalApi': True})
            send(proc.stdin, {'method': 'initialized'})
            current = workspace(rpc('accountSession/list', 2))
            if current != EXPECTED:
                return current
            thread = rpc(
                'thread/start',
                3,
                ephemeral=True,
                sandbox='read-only',
                approvalPolicy='never',
                dynamicTools=[{'name': 'ask_owner', 'description': 'Ask owner', 'inputSchema': SCHEMA}],
            )['thread']['id']
            profile(OTHER)
            assert workspace(rpc('accountSession/list', 4)) == EXPECTED
            turn = rpc('turn/start', 5, threadId=thread, input=[{'type': 'text', 'text': GOAL}])['turn']['id']
            for line in proc.stdout:
                row = json.loads(line)
                if row.get('method') == 'item/tool/call':
                    p = row['params']
                    assert p['threadId'] == thread and p['turnId'] == turn
                    assert p['tool'] == 'ask_owner' and p['arguments'] == {'question': QUESTION}
                    assert workspace(rpc('accountSession/list', 6)) == EXPECTED
                    answer = {'success': True, 'contentItems': [{'type': 'inputText', 'text': ANSWER}]}
                    send(proc.stdin, {'id': row['id'], 'result': answer})
                if row.get('method') == 'turn/completed':
                    result = row['params']
                    assert result['threadId'] == thread and result['turn']['id'] == turn
                    assert result['turn']['status'] == 'completed' and Path('answered').exists()
                    return current
            raise RuntimeError('incomplete turn')
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def main():
    if (
        not __debug__
        or [name for _, name in socket.if_nameindex()] != ['lo']
        or not os.path.exists('/proc/self/ns/net')
        or any(line.split()[0] != 'lo' for line in Path('/proc/net/route').read_text().splitlines()[1:])
    ):
        raise SystemExit('Requires isolated loopback')

    def expired(*args):
        raise TimeoutError('client did not finish')

    signal.signal(signal.SIGALRM, expired)
    signal.alarm(30)
    with (
        tempfile.TemporaryDirectory(dir='/tmp') as home,
        chdir(home),
        ThreadingHTTPServer(('127.0.0.1', 0), AccountPeer) as peer,
    ):
        env = {'HOME': home, 'CODEX_HOME': home, 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8'}
        url = f'http://127.0.0.1:{peer.server_port}'
        Path('config.toml').write_text(f"""chatgpt_base_url = "{url}"
model_provider = "fixture"
model = "gpt-5.4"
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
requires_openai_auth = true
""")
        AccountPeer.matched.clear()
        profile(EXPECTED)
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        try:
            assert probe(env) == EXPECTED
            assert AccountPeer.matched == [True, True]
            assert probe(env) == OTHER
            assert AccountPeer.matched == [True, True]
        finally:
            peer.shutdown()
    print(
        'Codex kept the selected workspace for the goal and tool answer. The probe withheld the next goal after restart under a different workspace.'
    )


if __name__ == '__main__':
    main()
