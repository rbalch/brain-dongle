"""Codex rollout files (`sessions/YYYY/MM/DD/rollout-*.jsonl`) to sessions, turns and tool calls.

One pass over the lines, never looking ahead. Records are built at the end of the file so that a
later abort can still mark an earlier turn or call.

Denials are a guess from the public source, not from a sample (see `_DENIED_BY_USER`).
"""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from brain_dongle.records import ParseContext, Session, ToolCall, Turn

_INJECTED_PREFIXES = ('<environment_context>', '<user_instructions>', '<turn_aborted>', '<skill>')
_CALL_TYPES = ('function_call', 'custom_tool_call')
_OUTPUT_TYPES = ('function_call_output', 'custom_tool_call_output')
_ITEM_TYPES = ('message', *_CALL_TYPES, *_OUTPUT_TYPES)

# How codex-rs/core/src/tools/events.rs turns a rejected approval into the tool output text
# (`ToolError::Rejected`), and what approvals.rs puts in it by source. A guess for rollouts: no sample.
# https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/events.rs
# https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/approvals.rs
_DENIED_BY_USER = frozenset({'exec command rejected by user', 'patch rejected by user', 'rejected by user'})
_DENIED_BY_POLICY = frozenset({'rejected by configuration', 'automatic approval review denied the action'})
# Output of a call the user aborted (AbortedToolOutput in codex-rs/core/src/tools/context.rs):
# "aborted by user after 1.2s", or for exec_command "Wall time: 1.2 seconds\naborted by user".
# "aborted before handler start: rollout budget exhausted" (registry.rs) is a budget stop, not an interrupt.
# https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/context.rs
_ABORTED_TEXT = re.compile(
    r'aborted by user after \d+(\.\d+)?s|Wall time: \d+(\.\d+)? seconds\naborted by user',
)
_DECLINED_EVENTS = ('exec_command_end', 'patch_apply_end')


def accepts(rel_path: str) -> bool:
    return rel_path.endswith('.jsonl')


def _ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _blocks_text(content: object, kinds: tuple[str, ...]) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ''
    parts = [
        b['text'] for b in content if isinstance(b, dict) and b.get('type') in kinds and isinstance(b.get('text'), str)
    ]
    return '\n'.join(parts)


def _git(git: object, meta: dict[str, Any]) -> str | None:
    """The branch from a `git` object; the rest of it goes into `meta['git']`."""
    if not isinstance(git, dict):
        return None
    rest = {k: v for k, v in git.items() if k != 'branch'}
    if rest:
        meta['git'] = rest
    branch = git.get('branch')
    return branch if isinstance(branch, str) else None


def _exit_code(text: str) -> int | None:
    if not text.startswith('{'):
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    meta = data.get('metadata') if isinstance(data, dict) else None
    code = meta.get('exit_code') if isinstance(meta, dict) else None
    return code if isinstance(code, int) and not isinstance(code, bool) else None


@dataclass
class _Turn:
    line: int
    role: str
    ts: datetime | None
    text: str
    model: str | None = None
    interrupted: bool = False


@dataclass
class _Call:
    turn: _Turn
    call_id: str
    name: str
    input: Any
    ts: datetime | None
    line: int
    output: str | None = None
    outcome: str = 'unknown'
    denied_by: str | None = None
    declined: bool = False


@dataclass
class _State:
    turns: list[_Turn] = field(default_factory=list)
    calls: dict[str, _Call] = field(default_factory=dict)
    since_user: list[_Turn] = field(default_factory=list)  # assistant turns since the last user turn
    open_calls: list[_Call] = field(default_factory=list)  # calls since the last user turn with no output
    model: str | None = None


def _classify(call: _Call) -> None:
    if call.outcome == 'interrupted':  # an abort already marked it; a later output never overwrites that
        return
    text = (call.output or '').strip()
    if text in _DENIED_BY_POLICY:
        call.outcome, call.denied_by = 'denied', 'policy'
    elif text in _DENIED_BY_USER:
        call.outcome, call.denied_by = 'denied', 'user'
    elif call.declined:  # events.rs reports every ToolError::Rejected as declined, so the cause is unknown
        call.outcome, call.denied_by = 'denied', None
    elif _ABORTED_TEXT.match(text):
        call.outcome = 'interrupted'
    else:
        code = _exit_code(text)
        call.outcome = 'unknown' if code is None else 'ok' if code == 0 else 'error'


def _output_text(raw: object) -> str:
    if isinstance(raw, str):
        return raw
    if isinstance(raw, list):
        return _blocks_text(raw, ('input_text', 'output_text', 'text'))
    if isinstance(raw, dict):
        content = raw.get('content')
        return content if isinstance(content, str) else json.dumps(raw)
    return ''


def _add_message(st: _State, line: int, ts: datetime | None, payload: dict[str, Any]) -> None:
    role = payload.get('role')
    if role not in ('user', 'assistant'):
        return
    text = _blocks_text(payload.get('content'), ('input_text', 'output_text'))
    if role == 'user' and text.lstrip().startswith(_INJECTED_PREFIXES):
        return
    turn = _Turn(line=line, role=role, ts=ts, text=text, model=st.model if role == 'assistant' else None)
    st.turns.append(turn)
    if role == 'user':
        st.since_user.clear()
        st.open_calls.clear()
    else:
        st.since_user.append(turn)


def _synthetic(st: _State, line: int, ts: datetime | None) -> _Turn:
    turn = _Turn(line=line, role='assistant', ts=ts, text='', model=st.model)
    st.turns.append(turn)
    st.since_user.append(turn)
    return turn


def _add_call(st: _State, line: int, ts: datetime | None, payload: dict[str, Any]) -> None:
    call_id = payload.get('call_id')
    name = payload.get('name')
    if not isinstance(call_id, str) or not isinstance(name, str) or call_id in st.calls:
        return
    if payload['type'] == 'custom_tool_call':
        value: Any = {'text': payload.get('input')}
    else:
        args = payload.get('arguments')
        try:
            value = json.loads(args) if isinstance(args, str) else args
        except ValueError:
            value = {'text': args}
    turn = st.since_user[-1] if st.since_user else _synthetic(st, line, ts)
    call = _Call(turn=turn, call_id=call_id, name=name, input=value, ts=ts, line=line)
    st.calls[call_id] = call
    st.open_calls.append(call)


def _add_output(st: _State, payload: dict[str, Any]) -> None:
    call = st.calls.get(str(payload.get('call_id')))
    if call is None:
        return
    call.output = _output_text(payload.get('output'))
    _classify(call)
    if call in st.open_calls:
        st.open_calls.remove(call)


def _abort(st: _State, line: int, ts: datetime | None) -> None:
    turn = st.since_user[-1] if st.since_user else _synthetic(st, line, ts)
    turn.interrupted = True
    for call in st.open_calls:
        call.outcome = 'interrupted'
    st.open_calls.clear()


def _event(st: _State, line: int, ts: datetime | None, payload: dict[str, Any]) -> None:
    kind = payload.get('type')
    if kind == 'turn_aborted' and payload.get('reason') == 'interrupted':
        _abort(st, line, ts)
    elif kind in _DECLINED_EVENTS and payload.get('status') == 'declined':
        call = st.calls.get(str(payload.get('call_id')))
        if call is not None:
            call.declined = True
            _classify(call)


def _item(st: _State, line: int, ts: datetime | None, payload: dict[str, Any]) -> None:
    kind = payload.get('type')
    if kind == 'message':
        _add_message(st, line, ts, payload)
    elif kind in _CALL_TYPES:
        _add_call(st, line, ts, payload)
    elif kind in _OUTPUT_TYPES:
        _add_output(st, payload)


def parse(path: Path, ctx: ParseContext) -> Iterator[Session | Turn | ToolCall]:
    st = _State()
    session_id: str | None = None
    cwd: str | None = None
    branch: str | None = None
    meta: dict[str, Any] = {}
    model: str | None = None
    header = False
    first_ts: datetime | None = None
    started: datetime | None = None
    last_ts: datetime | None = None
    with path.open(encoding='utf-8', errors='replace') as fh:
        for n, raw in enumerate(fh, start=1):
            try:
                obj = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(obj, dict):
                continue
            ts = _ts(obj.get('timestamp'))
            if ts is not None:
                first_ts = first_ts or ts
                last_ts = ts
            kind = obj.get('type')
            payload = obj.get('payload')
            if kind is None and 'payload' not in obj:
                if session_id is None and isinstance(obj.get('id'), str):  # old header line
                    session_id, started, header = obj['id'], ts, True
                    branch = _git(obj.get('git'), meta)
                continue
            if not isinstance(payload, dict):
                if kind in _ITEM_TYPES:  # old top-level items: the line is the payload
                    _item(st, n, ts, obj)
                continue
            if kind == 'session_meta':
                if session_id is None and isinstance(payload.get('id'), str):
                    session_id = payload['id']
                    started = _ts(payload.get('timestamp')) or ts
                    cwd = payload.get('cwd')
                    branch = _git(payload.get('git'), meta)
                    for key in ('cli_version', 'model_provider'):
                        if payload.get(key) is not None:
                            meta[key] = payload[key]
            elif kind == 'turn_context':
                if isinstance(payload.get('model'), str):
                    st.model = payload['model']
                    model = model or st.model
            elif kind == 'response_item':
                _item(st, n, ts, payload)
            elif kind == 'event_msg':
                _event(st, n, ts, payload)

    sid = session_id or Path(ctx.rel_path).stem
    yield Session(
        source_session_id=sid,
        cwd=cwd,
        git_branch=branch,
        model=model,
        started_at=started or first_ts,
        ended_at=started if header else last_ts,
        meta=meta or None,
    )
    ids = {id(t): f'{sid}:{t.line}' for t in st.turns}
    for seq, t in enumerate(st.turns):
        yield Turn(
            source_session_id=sid,
            source_turn_id=ids[id(t)],
            seq=seq,
            role=t.role,
            ts=t.ts,
            text=t.text,
            interrupted=t.interrupted,
            model=t.model,
            line=t.line,
        )
    for c in st.calls.values():
        yield ToolCall(
            source_turn_id=ids[id(c.turn)],
            source_call_id=c.call_id,
            name=c.name,
            input=c.input,
            output=c.output,
            is_error=c.outcome == 'error',
            outcome=c.outcome,
            denied_by=c.denied_by,
            ts=c.ts,
            line=c.line,
        )


def practice_action(name: str, value: object) -> tuple[str, str | None, str | None] | None:
    if name not in ('exec_command', 'shell_command') or not isinstance(value, dict):
        return None
    command = value.get('cmd' if name == 'exec_command' else 'command')
    if not isinstance(command, str) or not command:
        return None
    description, cwd = value.get('description'), value.get('workdir')
    return command, description if isinstance(description, str) else None, cwd if isinstance(cwd, str) else None
