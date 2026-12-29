"""Fake client streams for connected sessions."""

import os

import pytest

from brain_dongle.console import client


@pytest.mark.parametrize(('kind', 'mode'), [('Claude', 'write'), ('codex', 'plan'), ('Other', 'work')])
def test_bad_launch_cannot_start_a_client(kind, mode, monkeypatch):
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **kw: pytest.fail('unexpected client'))
    with pytest.raises(ValueError):
        client.run_client(kind, mode, None)


class Wire:
    def __init__(self, *rows):
        self.rows = iter(rows)
        self.sent = []

    def send(self, row):
        self.sent.append(row)

    def receive(self, deadline=None):
        return next(self.rows)


SID = '9141e342-f07d-4332-8e3d-50c069de8c28'
GOAL = 'Check the catalog'
ASK = {'question': 'Reuse the table?', 'choices': ['Yes', 'No'], 'free_reply': False}
PARAMS = {'tool': 'ask_owner', 'arguments': ASK, 'threadId': SID, 'turnId': 't1', 'callId': 'c1'}
CALL = {'method': 'item/tool/call', 'id': 42, 'params': PARAMS}
POLICY = {'type': 'readOnly', 'networkAccess': False}
COMPLETED = {'type': 'dynamicToolCall', 'id': 'c1', 'success': True, 'status': 'completed'}
TURN = {'method': 'turn/completed', 'params': {'threadId': SID, 'turn': {'id': 't1', 'status': 'completed'}}}


@pytest.fixture
def bridge():
    from unittest.mock import Mock

    owner = Mock()
    owner.take.side_effect = [GOAL, None]
    owner.ask.return_value = 'Yes'
    owner.closed = False
    return owner


def codex(*rows, policy=POLICY, servers=None, layers=None, settings=None, thread=None):
    cwd = os.getcwd()
    config = {
        'features': {'apps': False, 'plugins': False, 'hooks': False},
        'mcp_servers': servers or {},
        'model_provider': 'openai',
    } | (settings or {})
    start = {
        'thread': {'id': SID, 'cwd': cwd},
        'cwd': cwd,
        'modelProvider': 'openai',
        'runtimeWorkspaceRoots': [cwd],
        'sandbox': policy,
        'approvalPolicy': 'never',
    } | (thread or {})
    return Wire(
        {'id': 1, 'result': {}},
        {'id': 0, 'result': {'config': config, 'layers': layers or [{'name': {'type': 'user'}}]}},
        {'id': 2, 'result': start},
        {'id': 3, 'result': {'turn': {'id': 't1', 'status': 'inProgress'}}},
        *rows,
    )


def receipt(**changes):
    return {'method': 'item/completed', 'params': {'threadId': SID, 'turnId': 't1', 'item': COMPLETED | changes}}


def test_bound_turn_and_answer_confirmed_separately(bridge):
    wire = codex(CALL, receipt(), TURN)
    client._codex(wire, 'plan', bridge)
    bridge.ready.assert_called_once_with(SID)
    bridge.ask.assert_called_once_with('Reuse the table?', choices=('Yes', 'No'), free_reply=False, kind='answer')
    assert bridge.started.call_count == 2
    bridge.idle.assert_called_once()
    assert wire.sent[-1]['id'] == 42
    assert wire.sent[-1]['result']['contentItems'] == [{'type': 'inputText', 'text': 'Yes'}]


@pytest.mark.parametrize(
    'config',
    [
        {'policy': POLICY | {'type': 'workspaceWrite'}},
        {'policy': POLICY | {'networkAccess': True}},
        {'servers': {'extra': {'command': 'external'}}},
    ],
)
def test_plan_cannot_activate_under_a_wider_policy(bridge, config):
    with pytest.raises(RuntimeError):
        client._codex(codex(**config), 'plan', bridge)
    bridge.ready.assert_not_called()


@pytest.mark.parametrize(
    'change', [{'turnId': 't2'}, {'threadId': 'other'}, {'tool': 'shell'}, {'arguments': ASK | {'session': 'other'}}]
)
def test_changed_tool_request_never_reaches_owner(change, bridge):
    with pytest.raises(RuntimeError):
        client._codex(codex(CALL | {'params': PARAMS | change}), 'plan', bridge)
    bridge.ask.assert_not_called()


@pytest.mark.parametrize('answer', [None, 'Other', '\x1b'])
def test_missing_or_invalid_reply_does_not_reach_client(bridge, answer):
    bridge.ask.return_value = answer
    wire = codex(CALL)
    with pytest.raises(RuntimeError):
        client._codex(wire, 'plan', bridge)
    assert wire.sent[-1]['method'] == 'turn/start'
    bridge.started.assert_called_once()


@pytest.mark.parametrize('bad', [receipt(id='different'), receipt(success=False), receipt(status='failed'), TURN])
def test_unconfirmed_reply_never_gets_a_receipt(bridge, bad):
    with pytest.raises(RuntimeError):
        client._codex(codex(CALL, bad, TURN), 'plan', bridge)
    bridge.started.assert_called_once()
    bridge.idle.assert_not_called()


def test_shell_permission_never_becomes_an_owner_question(bridge):
    wire = codex({'id': 7, 'method': 'item/commandExecution/requestApproval', 'params': {}})
    with pytest.raises(RuntimeError):
        client._codex(wire, 'plan', bridge)
    assert wire.sent[-1]['method'] == 'turn/start'
    bridge.ask.assert_not_called()


def claude(*rows):
    return Wire(
        {
            'type': 'control_response',
            'response': {'request_id': 'init', 'subtype': 'success', 'response': {'current_permission_mode': 'plan'}},
        },
        {
            'type': 'control_request',
            'request_id': 'list',
            'request': {'subtype': 'mcp_message', 'server_name': 'owner', 'message': {'method': 'tools/list', 'id': 1}},
        },
        *rows,
    )


@pytest.mark.parametrize(
    'change', [{'session_id': 'other'}, {'isReplay': False}, {'message': {'content': 'replacement'}}]
)
def test_claude_replay_must_match_the_assignment(bridge, change):
    user = {'type': 'user', 'session_id': SID, 'isReplay': True, 'message': {'content': GOAL}}
    with pytest.raises(RuntimeError):
        client._claude(claude(user | change), 'plan', bridge, SID)
    bridge.started.assert_not_called()


@pytest.mark.parametrize(
    'extra', [{'_meta': {'claudecode/toolUseId': 'other'}}, {'arguments': ASK | {'question': 'Other?'}}]
)
def test_claude_needs_the_same_call_id_and_text(bridge, extra):
    params = {'name': 'ask_owner', 'arguments': ASK, '_meta': {'claudecode/toolUseId': 'tool1'}}
    request = {
        'subtype': 'mcp_message',
        'server_name': 'owner',
        'message': {'method': 'tools/call', 'params': params | extra},
    }
    active = {'name': 'mcp__owner__ask_owner', 'id': 'tool1', 'input': ASK}
    with pytest.raises(RuntimeError):
        client._mcp(Wire(), {'request': request}, bridge, active)
    bridge.ask.assert_not_called()


def test_progress_and_feedback_are_distinct(bridge):
    client._tool(bridge, 'report_progress', {'question': 'Reviewing tests'})
    bridge.update.assert_called_once_with('Reviewing tests')
    bridge.ask.assert_not_called()
    client._tool(bridge, 'propose_feedback', {'question': 'Add two tests?'})
    bridge.ask.assert_called_once_with('Add two tests?', kind='feedback', choices=(), free_reply=True)


@pytest.mark.parametrize(
    'notice',
    [
        b'',
        b'{"type":"control_cancel_request"}\n',
        b'{"method":"thread/closed"}\n',
        b'{"method":"turn/completed","params":{"turn":{"status":"interrupted"}}}\n',
    ],
)
def test_cancel_or_exit_closes_the_bridge(bridge, notice):
    from io import BytesIO
    from types import SimpleNamespace

    wire = client._Wire(SimpleNamespace(stdout=BytesIO(notice)), bridge)
    assert wire.closed.wait(3)
    with pytest.raises(RuntimeError):
        wire.send({'text': 'late reply'})


def test_claude_rejects_write_capable_planning_session(bridge):
    wire = claude(
        {'type': 'system', 'subtype': 'init', 'session_id': SID, 'permissionMode': 'plan', 'tools': ['Read', 'Edit']}
    )
    with pytest.raises(RuntimeError):
        client._claude(wire, 'plan', bridge, SID)
    bridge.started.assert_not_called()


def test_claude_permission_prompt_is_not_a_question(bridge):
    request = {
        'type': 'control_request',
        'request_id': 'p',
        'request': {'subtype': 'can_use_tool', 'tool_name': 'Bash'},
    }
    wire = claude(request)
    with pytest.raises(RuntimeError):
        client._claude(wire, 'plan', bridge, SID)
    bridge.ask.assert_not_called()
    assert wire.sent[-1]['type'] == 'user'


def test_claude_rejects_duplicate_mcp_calls_before_answer_delivery(bridge):
    params = {'name': 'ask_owner', 'arguments': ASK, '_meta': {'claudecode/toolUseId': 'tool1'}}
    request = {
        'subtype': 'mcp_message',
        'server_name': 'owner',
        'message': {'method': 'tools/call', 'params': params, 'id': 10},
    }
    active = {'name': 'mcp__owner__ask_owner', 'id': 'tool1', 'input': ASK}
    wire = Wire()
    row = {'request': request, 'request_id': 'first'}
    client._mcp(wire, row, bridge, active)
    with pytest.raises(RuntimeError):
        client._mcp(wire, row | {'request_id': 'second'}, bridge, active)
    bridge.ask.assert_called_once()
    bridge.started.assert_not_called()


def test_never_execute_a_checkout_as_the_client(monkeypatch, tmp_path, bridge):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(client.shutil, 'which', lambda name: str(tmp_path / 'bin' / name))
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **kw: pytest.fail('unexpected process'))
    with pytest.raises(RuntimeError):
        client.run_client('Claude', 'plan', bridge)


@pytest.mark.parametrize('kind', ['Claude', 'Codex'])
def test_child_receives_no_console_or_other_service_keys(monkeypatch, tmp_path, bridge, kind):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(client.shutil, 'which', lambda name: '/usr/bin/' + name)
    keys = ['SLACK_BOT_TOKEN', 'BDONGLE_COMPANY_SLACK_TOKEN', 'GITHUB_TOKEN', 'GH_TOKEN', 'PYTHONPATH']
    for name in keys:
        monkeypatch.setenv(name, 'fixture')

    def launch(argv, **kwargs):
        assert not set(keys).intersection(kwargs['env'])
        assert GOAL not in str(argv)
        assert not kwargs.get('shell')
        if kind == 'Claude':
            assert argv[argv.index('--tools') + 1] == 'Read,Grep,Glob'
            assert argv[argv.index('--permission-prompts') + 1] == 'none'
            assert '--restricted' in argv and '--strict-mcp-config' in argv
            assert 'proposed plan' in argv[argv.index('--append-system-prompt') + 1]
        else:
            assert 'mcp_servers={}' in argv
        raise FileNotFoundError

    monkeypatch.setattr(client.subprocess, 'Popen', launch)
    with pytest.raises(FileNotFoundError):
        client.run_client(kind, 'plan', bridge)
    bridge.ready.assert_not_called()


@pytest.mark.parametrize(
    'change',
    [
        {'thread': {'cwd': '/other'}},
        {'thread': {'thread': {'id': SID, 'cwd': '/other'}}},
        {'thread': {'runtimeWorkspaceRoots': [os.getcwd(), '/other']}},
        {'thread': {'modelProvider': 'other'}},
        {'layers': [{'name': {'type': 'project'}}]},
        {'settings': {'features': {'hooks': True}}},
        {'settings': {'notify': ['unreviewed']}},
    ],
)
def test_reject_different_checkout_or_unverified_config(bridge, change):
    with pytest.raises(RuntimeError):
        client._codex(codex(TURN, **change), 'plan', bridge)
    bridge.ready.assert_not_called()


@pytest.mark.parametrize(
    'change', [{'writableRoots': ['/other']}, {'excludeTmpdirEnvVar': False}, {'excludeSlashTmp': False}]
)
def test_work_cannot_write_outside_checkout(bridge, change):
    policy = {
        'type': 'workspaceWrite',
        'networkAccess': False,
        'writableRoots': [],
        'excludeTmpdirEnvVar': True,
        'excludeSlashTmp': True,
    }
    with pytest.raises(RuntimeError):
        client._codex(codex(TURN, policy=policy | change), 'work', bridge)
    bridge.ready.assert_not_called()


def test_repo_config_stops_before_start(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / '.codex').mkdir()
    (tmp_path / '.codex/config.toml').write_text('model_provider = "unreviewed"')
    monkeypatch.setattr(client.shutil, 'which', lambda name: '/usr/bin/codex')
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **kw: pytest.fail('unexpected client'))
    with pytest.raises(RuntimeError):
        client.run_client('Codex', 'plan', None)


@pytest.mark.parametrize(('kind', 'env'), [('Claude', 'CLAUDE_CONFIG_DIR'), ('Codex', 'CODEX_HOME')])
def test_profile_inside_checkout_never_launches(tmp_path, monkeypatch, kind, env):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv(env, str(tmp_path / 'local-profile'))
    monkeypatch.setattr(client.shutil, 'which', lambda name: '/usr/bin/' + name)
    monkeypatch.setattr(client.subprocess, 'Popen', lambda *a, **kw: pytest.fail('unexpected client'))
    with pytest.raises(RuntimeError):
        client.run_client(kind, 'work', None)


def test_planning_requires_an_owner_decision_and_prioritizes_pr_drafts(bridge):
    wire = codex(TURN)
    client._codex(wire, 'plan', bridge)
    thread = next(msg['params'] for msg in wire.sent if msg.get('method') == 'thread/start')
    guide = thread['developerInstructions']
    assert 'proposed plan' in guide and 'ask_owner' in guide and 'propose_feedback' in guide
    tools = {t['name']: t['inputSchema']['properties'] for t in thread['dynamicTools']}
    assert tools['report_progress']['question']['maxLength'] == 500
    assert tools['ask_owner']['question']['maxLength'] == 4000
    assert tools['ask_owner']['choices']['items']['maxLength'] == 256
