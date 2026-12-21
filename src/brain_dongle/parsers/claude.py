"""Claude Code transcripts: one JSONL file per session, plus `<session>/subagents/agent-*.jsonl`."""

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

from brain_dongle.records import ParseContext, Record, Session, ToolCall, Turn

INTERRUPT_MARKER = '[Request interrupted by user'
_MAIN = re.compile(r'[^/]+/[^/]+\.jsonl')
_SUBAGENT = re.compile(r'[^/]+/([^/]+)/subagents/(?:.+/)?agent-([^/]+)\.jsonl')


def accepts(rel_path: str) -> bool:
    """`<project>/<session>.jsonl` and `<project>/<session>/subagents/**/agent-*.jsonl`. Everything else is landed only."""
    return bool(_MAIN.fullmatch(rel_path) or _SUBAGENT.fullmatch(rel_path))


def _ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def _blocks(content: object) -> list[dict[str, Any]]:
    if not isinstance(content, list):
        return []
    return [b for b in content if isinstance(b, dict)]


def _text(content: object) -> str:
    """Text of a message: the string itself, or the text blocks joined by newlines."""
    if isinstance(content, str):
        return content
    return '\n'.join(b['text'] for b in _blocks(content) if b.get('type') == 'text' and isinstance(b.get('text'), str))


def _result_text(content: object) -> str | None:
    if content is None:
        return None
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return _text(content)
    return json.dumps(content)


@dataclass
class _Call:
    turn_id: str
    call_id: str
    name: str
    input: Any
    ts: datetime | None
    line: int
    output: str | None = None
    is_error: bool | None = None
    answered: bool = False
    denied_by: str | None = None
    interrupted: bool = False
    denied: bool = False

    def outcome(self) -> str:
        if self.denied:
            return 'denied'
        if self.interrupted:
            return 'interrupted'
        if not self.answered:
            return 'unknown'
        return 'error' if self.is_error else 'ok'


@dataclass
class _State:
    turns: list[Turn] = field(default_factory=list)
    calls: dict[str, _Call] = field(default_factory=dict)
    last_assistant: int | None = None


def _read(path: Path) -> tuple[list[tuple[int, dict[str, Any]]], int]:
    """The JSON-object lines as (line number, record), and how many non-blank lines were skipped."""
    raw = path.read_bytes().decode('utf-8')
    records: list[tuple[int, dict[str, Any]]] = []
    skipped = 0
    for number, line in enumerate(raw.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            obj = None
        if isinstance(obj, dict):
            records.append((number, obj))
        else:
            skipped += 1
    if raw.strip() and not records:
        raise ValueError(f'{path.name}: no valid JSON line')
    return records, skipped


def _fill_result(state: _State, record: dict[str, Any], blocks: list[dict[str, Any]]) -> None:
    decision = record.get('permissionDecision')
    result = record.get('toolUseResult')
    for block in blocks:
        call = state.calls.get(str(block.get('tool_use_id')))
        if call is None:
            continue
        call.answered = True
        call.output = _result_text(block.get('content'))
        call.is_error = bool(block.get('is_error')) if 'is_error' in block else None
        if isinstance(decision, dict) and decision.get('decision') == 'reject':
            call.denied = True
            call.denied_by = 'user' if decision.get('source') == 'user_reject' else 'policy'
        if isinstance(result, dict) and result.get('interrupted') is True:
            call.interrupted = True


def parse(path: Path, ctx: ParseContext) -> Iterator[Record]:
    lines, skipped = _read(path)
    sub = _SUBAGENT.fullmatch(ctx.rel_path)
    if sub is None and not _MAIN.fullmatch(ctx.rel_path):
        raise ValueError(f'unexpected transcript path {ctx.rel_path!r}')
    session_id: str | None = None
    parent_id: str | None = None
    if sub:
        parent_id = sub.group(1)
        session_id = f'{parent_id}/agent-{sub.group(2)}'
    state = _State()
    cwd = branch = model = title = None
    stamps: list[datetime] = []
    for number, record in lines:
        kind = record.get('type')
        if kind == 'ai-title':
            if isinstance(record.get('aiTitle'), str):
                title = record['aiTitle']
            continue
        if kind not in ('user', 'assistant'):
            continue
        message = record.get('message')
        message = message if isinstance(message, dict) else {}
        content = message.get('content')
        blocks = _blocks(content)
        if session_id is None:
            found = record.get('sessionId')
            session_id = found if isinstance(found, str) else path.stem
        if kind == 'user' and blocks and all(b.get('type') == 'tool_result' for b in blocks):
            _fill_result(state, record, blocks)
            continue
        cwd = cwd or record.get('cwd') or None
        branch = branch or record.get('gitBranch') or None
        ts = _ts(record.get('timestamp'))
        if ts is not None:
            stamps.append(ts)
        turn_id = record.get('uuid')
        turn_id = turn_id if isinstance(turn_id, str) else f'{session_id}:L{number}'
        text = _text(content)
        turn_model = message.get('model') if kind == 'assistant' else None
        turn_model = turn_model if isinstance(turn_model, str) else None
        if turn_model and turn_model != '<synthetic>' and model is None:
            model = turn_model
        interrupted_by = kind == 'user' and (INTERRUPT_MARKER in text)
        if interrupted_by and state.last_assistant is not None:
            prior = state.turns[state.last_assistant]
            state.turns[state.last_assistant] = replace(prior, interrupted=True)
        parent = record.get('parentUuid')
        state.turns.append(
            Turn(
                source_session_id=session_id,
                source_turn_id=turn_id,
                seq=len(state.turns),
                role=kind,
                ts=ts,
                text=text,
                model=turn_model,
                parent_source_turn_id=parent if isinstance(parent, str) else None,
                line=number,
            )
        )
        if kind == 'assistant':
            state.last_assistant = len(state.turns) - 1
            for block in blocks:
                call_id = block.get('id')
                if block.get('type') == 'tool_use' and isinstance(call_id, str):
                    state.calls[call_id] = _Call(
                        turn_id=turn_id,
                        call_id=call_id,
                        name=str(block.get('name')),
                        input=block.get('input'),
                        ts=ts,
                        line=number,
                    )
        else:
            _fill_result(state, record, [b for b in blocks if b.get('type') == 'tool_result'])
    if session_id is None or not state.turns:
        return  # no user or assistant record: nothing to key a session on
    yield Session(
        source_session_id=session_id,
        cwd=cwd,
        git_branch=branch,
        model=model,
        title=title,
        started_at=min(stamps) if stamps else None,
        ended_at=max(stamps) if stamps else None,
        parent_source_session_id=parent_id,
        meta={'skipped_lines': skipped},
    )
    yield from state.turns
    for call in state.calls.values():
        yield ToolCall(
            source_turn_id=call.turn_id,
            source_call_id=call.call_id,
            name=call.name,
            input=call.input,
            output=call.output,
            is_error=call.is_error,
            outcome=call.outcome(),
            denied_by=call.denied_by,
            ts=call.ts,
            line=call.line,
        )


def practice_action(name: str, value: object) -> tuple[str, str | None, str | None] | None:
    if name != 'Bash' or not isinstance(value, dict):
        return None
    command = value.get('command')
    if not isinstance(command, str) or not command:
        return None
    description = value.get('description')
    return command, description if isinstance(description, str) else None, None
