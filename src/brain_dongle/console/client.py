"""Opt-in client sessions. Only structured owner tools cross the local bridge."""

import json
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path
from uuid import UUID, uuid4

_GUIDE = (
    'Use ask_owner for decisions. Use propose_feedback for draft PR comments only. '
    'A reply cannot authorize commands or publishing. Use report_progress for short updates and results. '
    'Keep secrets, code and transcripts out of these tools. Only these tools reach the owner. '
    'Limit questions and drafts to 4000 characters, updates to 500 and each of up to 12 choices to 256.'
)
_PLAN = (
    ' For a planning goal, present your proposed plan and ask for a decision through ask_owner before '
    'finishing. Stay read-only even after a reply. For a PR review use propose_feedback instead.'
)


def _guide(mode):
    return _GUIDE + (_PLAN if mode == 'plan' else '')


_TOOLS = {
    'ask_owner': 'Ask the owner a question. Supply choices or allow a free reply.',
    'propose_feedback': 'Propose feedback to the owner for review. This does not publish anything.',
    'report_progress': 'Report a short progress update to the owner.',
}


def _schema(name):
    props = {'question': {'type': 'string', 'minLength': 1, 'maxLength': 500 if name == 'report_progress' else 4000}}
    if name == 'ask_owner':
        props.update(
            choices={'type': 'array', 'maxItems': 12, 'items': {'type': 'string', 'minLength': 1, 'maxLength': 256}},
            free_reply={'type': 'boolean'},
        )
    return {'type': 'object', 'properties': props, 'required': ['question'], 'additionalProperties': False}


def _require(ok):
    if not ok:
        raise RuntimeError('Client session or request could not be verified')


def _text(value, limit=4000):
    return (
        isinstance(value, str) and 0 < len(value) <= limit and value.strip() and value.replace('\n', ' ').isprintable()
    )


def _tool(bridge, name, args):
    _require(name in _TOOLS and isinstance(args, dict) and args.keys() <= _schema(name)['properties'].keys())
    question = args.get('question')
    _require(_text(question))
    if name == 'report_progress':
        _require(len(question) <= 500)
        bridge.update(question)
        return 'Update recorded.'
    choices, free = args.get('choices', []), args.get('free_reply', True)
    _require(isinstance(choices, list) and len(choices) <= 12 and all(_text(c, 256) for c in choices))
    _require(type(free) is bool and (free or choices))
    kind = 'feedback' if name == 'propose_feedback' else 'answer'
    answer = bridge.ask(question, choices=tuple(choices), free_reply=free, kind=kind)
    _require(_text(answer) and (free or answer in choices))
    return answer


class _Wire:
    """Detect child exit even while the owner is away."""

    def __init__(self, proc, bridge):
        self.proc = proc
        self.bridge = bridge
        self.incoming = queue.Queue(maxsize=128)
        self.closed = threading.Event()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        try:
            while line := self.proc.stdout.readline(4 * 1024 * 1024):
                if not line.endswith(b'\n'):
                    return
                row = json.loads(line)
                if (
                    not isinstance(row, dict)
                    or row.get('type') == 'control_cancel_request'
                    or row.get('method') in ('thread/closed', 'error')
                    or (row.get('method') == 'turn/completed' and row['params']['turn']['status'] != 'completed')
                    or (
                        row.get('type') == 'control_request'
                        and row['request'].get('message', {}).get('method') == 'notifications/cancelled'
                    )
                    or (row.get('type') == 'result' and row.get('is_error'))
                ):
                    return
                self.incoming.put_nowait(row)
        except (OSError, ValueError, RecursionError, queue.Full, KeyError, AttributeError, TypeError):
            pass
        finally:
            self.closed.set()
            self.bridge.close()

    def receive(self, deadline=None):
        while not self.closed.is_set() and not getattr(self.bridge, 'closed', False):
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError('Client did not acknowledge request')
            try:
                return self.incoming.get(timeout=0.5)
            except queue.Empty:
                continue
        raise RuntimeError('Client disconnected')

    def send(self, data):
        _require(not self.closed.is_set() and not getattr(self.bridge, 'closed', False))
        self.proc.stdin.write((json.dumps(data) + '\n').encode())
        self.proc.stdin.flush()


def _codex(wire, mode, bridge):
    def rpc(number, method, **params):
        wire.send({'id': number, 'method': method, 'params': params})
        deadline = time.monotonic() + 30
        while True:
            row = wire.receive(deadline)
            if 'id' in row:
                _require(row['id'] == number and 'result' in row and 'method' not in row)
                return row['result']

    rpc(1, 'initialize', clientInfo={'name': 'brain_dongle', 'version': '1'}, capabilities={'experimentalApi': True})
    wire.send({'method': 'initialized'})
    cwd = os.getcwd()
    result = rpc(0, 'config/read', includeLayers=True, cwd=cwd)
    _require(result['layers'] and all(layer['name']['type'] != 'project' for layer in result['layers']))
    settings = result['config']
    _require(not settings.get('notify'))
    _require(all(settings.get('features', {}).get(k) is False for k in ('apps', 'plugins', 'hooks')))
    _require(not any(server.get('enabled', True) for server in settings.get('mcp_servers', {}).values()))
    config = rpc(
        2,
        'thread/start',
        cwd=cwd,
        sandbox='read-only' if mode == 'plan' else 'workspace-write',
        approvalPolicy='never',
        ephemeral=True,
        developerInstructions=_guide(mode),
        dynamicTools=[
            {'name': name, 'description': desc, 'inputSchema': _schema(name)} for name, desc in _TOOLS.items()
        ],
    )
    policy = config['sandbox']
    _require(
        config.get('cwd') == cwd == config['thread'].get('cwd')
        and config.get('runtimeWorkspaceRoots') == [cwd]
        and config['modelProvider'] == (settings.get('model_provider') or 'openai')
        and config['approvalPolicy'] == 'never'
        and policy['type'] == ('readOnly' if mode == 'plan' else 'workspaceWrite')
        and policy.get('networkAccess') is False
        and not policy.get('writableRoots')
        and (
            mode == 'plan'
            or (
                policy.get('excludeTmpdirEnvVar') is True
                and policy.get('excludeSlashTmp') is True
                and policy.get('writableRoots') == []
            )
        )
    )
    session = config['thread']['id']
    _require(str(UUID(session)) == session)
    bridge.ready(session)
    number = 2
    while (goal := bridge.take()) is not None:
        _require(_text(goal))
        number += 1
        turn = rpc(number, 'turn/start', threadId=session, input=[{'type': 'text', 'text': goal}])['turn']
        _require(turn['status'] == 'inProgress' and _text(turn['id']))
        bridge.started()
        seen = set()
        waiting = None
        while True:
            row = wire.receive()
            method = row.get('method')
            data = row.get('params', {})
            if method == 'item/tool/call':
                _require(data['threadId'] == session and data['turnId'] == turn['id'] and not waiting)
                uid = data['callId']
                _require(_text(uid) and uid not in seen)
                seen.add(uid)
                answer = _tool(bridge, data['tool'], data['arguments'])
                if data['tool'] != 'report_progress':
                    waiting = uid
                wire.send(
                    {
                        'id': row['id'],
                        'result': {'success': True, 'contentItems': [{'type': 'inputText', 'text': answer}]},
                    }
                )
            elif 'id' in row:
                raise RuntimeError('Unsupported client request. Check the local terminal.')
            elif method == 'item/completed' and waiting and data['item']['id'] == waiting:
                _require(
                    data['threadId'] == session
                    and data['turnId'] == turn['id']
                    and data['item']['type'] == 'dynamicToolCall'
                    and data['item']['status'] == 'completed'
                    and data['item']['success'] is True
                )
                bridge.started()
                waiting = None
            elif method == 'turn/completed':
                _require(
                    data['threadId'] == session
                    and data['turn']['id'] == turn['id']
                    and data['turn']['status'] == 'completed'
                    and not waiting
                )
                bridge.idle()
                break


def _mcp(wire, row, bridge, active):
    request = row['request']
    _require(request['subtype'] == 'mcp_message' and request['server_name'] == 'owner')
    msg = request['message']
    method = msg['method']
    if method == 'initialize':
        result = {
            'protocolVersion': msg['params']['protocolVersion'],
            'capabilities': {'tools': {}},
            'serverInfo': {'name': 'owner', 'version': '1'},
        }
    elif method == 'tools/list':
        result = {
            'tools': [
                {'name': name, 'description': desc, 'inputSchema': _schema(name), 'annotations': {'readOnlyHint': True}}
                for name, desc in _TOOLS.items()
            ]
        }
    elif method == 'tools/call':
        name = msg['params']['name']
        args = msg['params']['arguments']
        _require(
            active is not None
            and active['name'] == 'mcp__owner__' + name
            and active['input'] == args
            and 'answered' not in active
            and msg['params']['_meta']['claudecode/toolUseId'] == active['id']
        )
        answer = _tool(bridge, name, args)
        result = {'content': [{'type': 'text', 'text': answer}]}
        active['answered'] = answer
    elif method == 'notifications/initialized':
        result = {}
    elif method in ('resources/list', 'prompts/list'):
        result = {method.split('/')[0]: []}
    else:
        raise RuntimeError('Unexpected owner tool request')
    payload = {'jsonrpc': '2.0', 'id': msg.get('id'), 'result': result}
    wire.send(
        {
            'type': 'control_response',
            'response': {'subtype': 'success', 'request_id': row['request_id'], 'response': {'mcp_response': payload}},
        }
    )


def _claude(wire, mode, bridge, session):
    wire.send(
        {
            'type': 'control_request',
            'request_id': 'init',
            'request': {'subtype': 'initialize', 'sdkMcpServers': ['owner']},
        }
    )
    # Complete tool discovery before blocking on the first assignment.
    initialized = listed = False
    deadline = time.monotonic() + 30
    while not (initialized and listed):
        row = wire.receive(deadline)
        if row['type'] == 'control_request':
            _mcp(wire, row, bridge, None)
            listed |= row['request']['message']['method'] == 'tools/list'
        elif row['type'] == 'control_response' and row['response']['request_id'] == 'init':
            reply = row['response']
            _require(reply['subtype'] == 'success' and reply['response']['current_permission_mode'] == mode)
            initialized = True
    bridge.ready(session)
    while (goal := bridge.take()) is not None:
        _require(_text(goal))
        wire.send({'type': 'user', 'message': {'role': 'user', 'content': goal}})
        accepted = False
        active = None
        seen = set()
        while True:
            row = wire.receive()
            if row['type'] == 'control_request':
                _mcp(wire, row, bridge, active)
            elif row['type'] == 'system' and row.get('subtype') == 'init':
                _require(row['session_id'] == session and row['permissionMode'] == mode)
                if mode == 'plan':
                    _require(set(row['tools']) <= {'Glob', 'Read', 'Grep', *[f'mcp__owner__{name}' for name in _TOOLS]})
            elif row['type'] in ('user', 'assistant', 'result'):
                _require(row['session_id'] == session)
                if row['type'] == 'result':
                    _require(accepted and not row['is_error'] and active is None)
                    bridge.idle()
                    break
                parts = row['message']['content']
                if row['type'] == 'user' and not accepted:
                    _require(
                        row.get('isReplay') is True and (parts == goal or parts == [{'type': 'text', 'text': goal}])
                    )
                    bridge.started()
                    accepted = True
                elif isinstance(parts, list):
                    for part in parts:
                        if (
                            row['type'] == 'assistant'
                            and part['type'] == 'tool_use'
                            and part['name'].startswith('mcp__owner__')
                        ):
                            _require(accepted and active is None and part['id'] not in seen)
                            seen.add(part['id'])
                            active = part
                        elif part['type'] == 'tool_result' and active and part['tool_use_id'] == active['id']:
                            _require(
                                row['type'] == 'user'
                                and not part.get('is_error')
                                and 'answered' in active
                                and part.get('content') == [{'type': 'text', 'text': active['answered']}]
                            )
                            if active['name'] != 'mcp__owner__report_progress':
                                bridge.started()
                            active = None


def run_client(kind, mode, bridge):
    """Run one private, opt-in client in the current verified directory."""
    if kind not in ('Claude', 'Codex') or mode not in ('plan', 'work'):
        raise ValueError('Invalid client or mode')
    base = Path.cwd()
    variable, folder_name = ('CODEX_HOME', '.codex') if kind == 'Codex' else ('CLAUDE_CONFIG_DIR', '.claude')
    profile = Path(os.environ.get(variable, Path.home() / folder_name)).resolve()
    _require(not profile.is_relative_to(base))
    program = shutil.which(kind.lower())
    _require(program and os.path.isabs(program) and not Path(program).resolve().is_relative_to(Path.cwd()))
    session = str(uuid4())
    permission = 'plan' if mode == 'plan' else 'manual'
    if kind == 'Claude':
        args = [
            '-p',
            '--verbose',
            '--restricted',
            '--strict-mcp-config',
            '--disable-slash-commands',
            '--permission-mode',
            permission,
            '--permission-prompts',
            'none',
            '--tools',
            'Read,Grep,Glob' if mode == 'plan' else 'Read,Grep,Glob,Edit,Write',
            '--input-format',
            'stream-json',
            '--output-format',
            'stream-json',
            '--replay-user-messages',
            '--session-id',
            session,
            '--append-system-prompt',
            _guide(mode),
            '--allowedTools',
            *[f'mcp__owner__{name}' for name in _TOOLS],
        ]
    else:
        # Refuse project settings before the app server can start any configured
        # processes. Account settings stay in the owner's Codex profile.
        for folder in (base, *base.parents):
            local = folder / '.codex'
            if local != profile:
                _require(not local.is_symlink() and not (local / 'config.toml').exists())
        args = [
            'app-server',
            '--stdio',
            '--disable',
            'apps',
            '--disable',
            'plugins',
            '--disable',
            'hooks',
            '-c',
            'mcp_servers={}',
            '-c',
            'sandbox_workspace_write.exclude_tmpdir_env_var=true',
            '-c',
            'sandbox_workspace_write.exclude_slash_tmp=true',
        ]
    env = {k: v for k, v in os.environ.items() if not k.startswith(('SLACK_', 'BDONGLE_', 'GH_', 'GITHUB_', 'PYTHON'))}
    with subprocess.Popen(
        [program, *args], env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            wire = _Wire(proc, bridge)
            if kind == 'Codex':
                _codex(wire, mode, bridge)
            else:
                _claude(wire, 'plan' if mode == 'plan' else 'default', bridge, session)
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()
            bridge.close()
