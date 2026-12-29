"""Exercise real clients with synthetic peers in a disposable Linux network namespace."""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import chdir
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

GOAL = 'Check payment retries.'
RESUME = 'Report ready for a new request.'
LATE = 'Synthetic stale reply.'
EXPIRED = 'Owner reply deadline passed.'
CHANNEL = 'Synthetic channel notification.'
ANSWER = 'Use the existing table.'
QUESTION = 'Reuse the table?'
SCHEMA = {
    'type': 'object',
    'properties': {'question': {'type': 'string'}},
    'required': ['question'],
    'additionalProperties': False,
}


def send(stream, data):
    print(json.dumps(data), file=stream, flush=True)


def wait_for(name, timeout=10):
    deadline = time.monotonic() + timeout
    while not Path(name).exists():
        if time.monotonic() >= deadline:
            raise TimeoutError(name)
        time.sleep(0.01)


def mcp():
    for line in sys.stdin:
        msg = json.loads(line)
        method = msg.get('method')
        if method == 'initialize':
            result = {
                'protocolVersion': msg['params']['protocolVersion'],
                'capabilities': {'tools': {}, 'experimental': {'claude/channel': {}}},
                'serverInfo': {'name': 'fixture', 'version': '1'},
            }
        elif method == 'notifications/initialized':
            Path('initialized').touch()
            send(
                sys.stdout, {'jsonrpc': '2.0', 'method': 'notifications/claude/channel', 'params': {'content': CHANNEL}}
            )
            continue
        elif method == 'tools/list':
            result = {'tools': [{'name': 'ask_owner', 'description': 'Ask a question', 'inputSchema': SCHEMA}]}
        elif (
            method == 'tools/call'
            and msg['params']['name'] == 'ask_owner'
            and msg['params']['arguments'] == {'question': QUESTION}
        ):
            assert not Path('asked').exists()
            Path('asked').touch()
            if Path('hold').exists():
                wait_for('release')
            else:
                mcp_result(msg['id'], ANSWER)
            # A competing tool response, or a stale response to a cancelled call.
            mcp_result(msg['id'], LATE)
            Path('late').touch()
            continue
        else:
            continue
        send(sys.stdout, {'jsonrpc': '2.0', 'id': msg['id'], 'result': result})


def mcp_result(request_id, text):
    result = {'content': [{'type': 'text', 'text': text}]}
    send(sys.stdout, {'jsonrpc': '2.0', 'id': request_id, 'result': result})


class Peer(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get('Content-Length', 0)))
        if LATE.encode() in body:
            Path('stale').touch()
        if RESUME.encode() in body:
            Path('resumed').touch()
        if self.path.endswith('/responses'):
            self.codex(body)
        elif self.path.startswith('/v1/messages'):
            self.claude(body)
        else:
            self.send_error(404)

    def start(self):
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream')
        self.end_headers()

    def event(self, kind, **data):
        line = json.dumps({'type': kind, **data})
        self.wfile.write(f'event: {kind}\ndata: {line}\n\n'.encode())

    def codex(self, body):
        req = json.loads(body)
        self.start()
        response = {'id': 'resp_123', 'object': 'response', 'status': 'in_progress', 'output': []}
        self.event('response.created', response=response)
        for output in req['input']:
            if output.get('type') == 'function_call_output' and output.get('call_id') == 'call_1':
                content = json.dumps(output.get('output'))
                if ANSWER in content:
                    Path('answered').touch()
                if EXPIRED in content:
                    Path('expired').touch()
        if any(Path(name).exists() for name in ('answered', 'expired', 'resumed')):
            item = {
                'id': 'msg_1',
                'type': 'message',
                'role': 'assistant',
                'content': [{'type': 'output_text', 'text': 'Done'}],
            }
        else:
            assert any(item.get('role') == 'user' and GOAL in json.dumps(item['content']) for item in req['input'])
            item = {
                'id': 'fc_1',
                'type': 'function_call',
                'name': 'ask_owner',
                'call_id': 'call_1',
                'arguments': json.dumps({'question': QUESTION}),
            }
        self.event('response.output_item.added', output_index=0, item=item)
        self.event('response.output_item.done', output_index=0, item=item)
        self.event('response.completed', response=response | {'status': 'completed', 'output': [item]})

    def claude(self, body):
        req = json.loads(body)
        messages = json.dumps(req['messages'])
        self.start()
        head = {
            'id': 'msg_123',
            'type': 'message',
            'role': 'assistant',
            'model': req['model'],
            'content': [],
            'stop_reason': None,
            'usage': {'input_tokens': 5, 'output_tokens': 1},
        }
        self.event('message_start', message=head)
        if CHANNEL in messages:
            Path('channel').touch()
        direct = any(
            message.get('role') == 'user'
            and (
                message['content'] == GOAL
                or any(
                    isinstance(part, dict) and part.get('type') == 'text' and part.get('text') == GOAL
                    for part in message['content']
                )
            )
            for message in req['messages']
        )
        for message in req['messages']:
            for part in message['content']:
                if (
                    isinstance(part, dict)
                    and part.get('type') == 'tool_result'
                    and part.get('tool_use_id') == 'toolu_123'
                ):
                    content = json.dumps(part.get('content'))
                    if part.get('is_error'):
                        if 'timeout' in content.lower() or 'timed out' in content.lower():
                            Path('expired').touch()
                    elif ANSWER in content:
                        Path('answered').touch()
        if direct and not Path('asked').exists():
            block = {'type': 'tool_use', 'id': 'toolu_123', 'name': 'mcp__fixture__ask_owner', 'input': {}}
            delta = {'type': 'input_json_delta', 'partial_json': json.dumps({'question': QUESTION})}
            stop = 'tool_use'
        else:
            block = {'type': 'text', 'text': ''}
            delta = {'type': 'text_delta', 'text': 'Done'}
            stop = 'end_turn'
        self.event('content_block_start', index=0, content_block=block)
        self.event('content_block_delta', index=0, delta=delta)
        self.event('content_block_stop', index=0)
        self.event('message_delta', delta={'stop_reason': stop, 'stop_sequence': None}, usage={'output_tokens': 10})
        self.event('message_stop')


def codex(env, url, case):
    Path('config.toml').write_text(f"""model_provider = "fixture"
model = "gpt-5.4"
[model_providers.fixture]
name = "Fixture"
base_url = "{url}/v1"
wire_api = "responses"
""")
    with subprocess.Popen(
        ['codex', 'app-server', '--stdio'], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as proc:
        try:
            assert proc.stdout and proc.stdin

            def rpc(method, number, **params):
                assert proc.stdout and proc.stdin
                send(proc.stdin, {'id': number, 'method': method, 'params': params})
                for line in proc.stdout:
                    row = json.loads(line)
                    if row.get('id') == number:
                        if 'error' in row:
                            raise ValueError(row['error'])
                        return row['result']
                raise ValueError('client exited')

            rpc('initialize', 1, clientInfo={'name': 'offline', 'version': '1'}, capabilities={'experimentalApi': True})
            send(proc.stdin, {'method': 'initialized'})
            assert rpc('account/read', 2, refreshToken=False)['account'] is None
            thread = rpc(
                'thread/start',
                3,
                ephemeral=True,
                sandbox='read-only',
                approvalPolicy='never',
                dynamicTools=[{'name': 'ask_owner', 'description': 'Ask owner', 'inputSchema': SCHEMA}],
            )['thread']['id']
            turn = rpc('turn/start', 4, threadId=thread, input=[{'type': 'text', 'text': GOAL}])['turn']['id']
            for line in proc.stdout:
                row = json.loads(line)
                method = row.get('method')
                if method == 'item/tool/call':
                    p = row['params']
                    assert (
                        p['threadId'] == thread
                        and p['turnId'] == turn
                        and p['tool'] == 'ask_owner'
                        and p['arguments'] == {'question': QUESTION}
                    )
                    assert not Path('asked').exists()
                    Path('asked').touch()
                    pending = row['id']
                    if case == 'cancel':
                        send(
                            proc.stdin,
                            {'id': 5, 'method': 'turn/interrupt', 'params': {'threadId': thread, 'turnId': turn}},
                        )
                    elif case == 'timeout':
                        # The dynamic tool host times out waiting for an owner reply.
                        try:
                            wait_for('owner_reply', timeout=0.2)
                        except TimeoutError:
                            tool_result(proc.stdin, pending, EXPIRED)
                        else:
                            raise AssertionError('Unexpected fixture reply')
                    else:
                        tool_result(proc.stdin, pending, ANSWER)
                        tool_result(proc.stdin, pending, LATE)
                if method == 'turn/completed':
                    assert row['params']['threadId'] == thread
                    assert row['params']['turn']['id'] == turn
                    assert row['params']['turn']['status'] == ('interrupted' if case == 'cancel' else 'completed')
                    break
            else:
                raise RuntimeError('Codex exited before turn completion')
            assert Path('asked').exists()
            if case != 'answer':
                tool_result(proc.stdin, pending, LATE)
            follow = rpc('turn/start', 6, threadId=thread, input=[{'type': 'text', 'text': RESUME}])['turn']['id']
            for line in proc.stdout:
                row = json.loads(line)
                if row.get('method') == 'turn/completed':
                    assert row['params']['threadId'] == thread
                    assert row['params']['turn']['id'] == follow and row['params']['turn']['status'] == 'completed'
                    break
            else:
                raise RuntimeError('Codex exited before follow-up')
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


def tool_result(stream, pending, text):
    send(
        stream,
        {'id': pending, 'result': {'success': text != EXPIRED, 'contentItems': [{'type': 'inputText', 'text': text}]}},
    )


def claude(env, url, case):
    if case != 'answer':
        Path('hold').touch()
    if case == 'timeout':
        env['MCP_TOOL_TIMEOUT'] = '1000'
    config = {'mcpServers': {'fixture': {'command': sys.executable, 'args': [str(Path(__file__).resolve()), 'mcp']}}}
    session = str(uuid4())
    env.update(
        ANTHROPIC_API_KEY='synthetic',
        ANTHROPIC_BASE_URL=url,
        CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC='1',
        CLAUDE_CONFIG_DIR=os.getcwd(),
    )
    status = subprocess.run(
        ['claude', 'auth', 'status', '--json'], capture_output=True, text=True, env=env, check=True, timeout=8
    )
    account = json.loads(status.stdout)
    assert account.get('loggedIn') and not account.get('orgId')
    cmd = [
        'claude',
        '-p',
        '--verbose',
        '--input-format',
        'stream-json',
        '--output-format',
        'stream-json',
        '--strict-mcp-config',
        '--mcp-config',
        json.dumps(config),
        '--allowedTools',
        'mcp__fixture__ask_owner',
        '--session-id',
        session,
        '--dangerously-load-development-channels',
        'server:fixture',
    ]
    with subprocess.Popen(cmd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        try:
            assert proc.stdout and proc.stdin
            send(proc.stdin, {'type': 'control_request', 'request_id': 'probe', 'request': {'subtype': 'initialize'}})
            for line in proc.stdout:
                msg = json.loads(line)
                if msg.get('type') == 'control_response' and msg['response']['request_id'] == 'probe':
                    account = msg['response']['response']['account']
                    assert account['apiKeySource'] == 'ANTHROPIC_API_KEY' and not account.get('organization')
                    break
            else:
                raise RuntimeError('Claude exited before initialization')
            for text in ('Ready', GOAL, RESUME):
                if text == GOAL:
                    assert Path('initialized').exists()

                send(proc.stdin, {'type': 'user', 'message': {'role': 'user', 'content': text}})
                cancelling = case == 'cancel' and text == GOAL
                if cancelling:
                    wait_for('asked')
                    send(
                        proc.stdin,
                        {'type': 'control_request', 'request_id': 'stop', 'request': {'subtype': 'interrupt'}},
                    )
                for line in proc.stdout:
                    msg = json.loads(line)
                    if msg.get('type') == 'control_response' and msg['response']['request_id'] == 'stop':
                        assert msg['response']['subtype'] == 'success'
                        Path('cancelled').touch()
                    if msg.get('type') == 'result':
                        assert msg['session_id'] == session
                        if cancelling:
                            assert msg['is_error'] and msg['subtype'] == 'error_during_execution'
                        else:
                            assert not msg['is_error']
                        if text == GOAL:
                            if case != 'answer':
                                Path('release').touch()
                            wait_for('late')
                        break
                else:
                    raise RuntimeError('Claude exited before a receipt')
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
        sys.exit('Requires isolated loopback')
    if sys.argv[1] == 'mcp':
        return mcp()

    def expired(*args):
        raise TimeoutError('client did not finish')

    signal.signal(signal.SIGALRM, expired)
    for case in ('answer', 'cancel', 'timeout'):
        signal.alarm(30)
        exercise(sys.argv[1], case)
        signal.alarm(0)


def exercise(client, case):
    with (
        tempfile.TemporaryDirectory(dir='/tmp') as home,
        chdir(home),
        ThreadingHTTPServer(('127.0.0.1', 0), Peer) as peer,
    ):
        env = {'HOME': home, 'CODEX_HOME': home, 'PATH': os.environ['PATH'], 'LANG': 'C.UTF-8'}
        threading.Thread(target=peer.serve_forever, daemon=True).start()
        try:
            {'claude': claude, 'codex': codex}[client](env, f'http://127.0.0.1:{peer.server_port}', case)
            assert Path('asked').exists()
            assert Path('answered').exists() == (case == 'answer')
            assert Path('expired').exists() == (case == 'timeout')
            if client == 'claude' and case == 'cancel':
                assert Path('cancelled').exists()
            assert Path('resumed').exists() and not Path('stale').exists()
            if client == 'claude' and case == 'answer':
                print('Channel notification observed:', Path('channel').exists())
        finally:
            peer.shutdown()
    label = 'tool host timeout' if client == 'codex' and case == 'timeout' else case
    print(client, label, 'passed. Billing identity unverified.', flush=True)


if __name__ == '__main__':
    main()
