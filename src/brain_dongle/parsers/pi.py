"""pi session parser: `inbox/<host>/pi/<cwd-slug>/*.jsonl` become sessions, turns and tool calls.

Entry envelope: `{type, id, parentId, timestamp, ...}`. A user abort is `stopReason == "aborted"`
(badlogic/pi-mono `packages/ai/src/types.ts` `StopReason`; `packages/agent/src/agent.ts` `handleRunFailure`).
`stopReason == "error"` is a failed reply, not an interrupt.
"""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

from brain_dongle.records import ParseContext, Record, Session, ToolCall, Turn

ABORTED = 'aborted'
# A tool cut off by a user abort comes back as an error result with exactly this text
# (badlogic/pi-mono packages/agent/src/agent-loop.ts @ d5f8a97, L626, L721, L750).
TOOL_ABORTED_TEXT = 'Operation aborted'
TURN_ROLES = ('user', 'assistant')


def accepts(rel_path: str) -> bool:
    return rel_path.endswith('.jsonl')


def _ts(value: Any) -> datetime | None:
    return datetime.fromisoformat(value) if isinstance(value, str) else None


def _read(path: Path) -> list[tuple[int, dict[str, Any]]]:
    """(1-based line, entry) per JSON line. A torn last line (no trailing newline) is skipped."""
    text = path.read_text(encoding='utf-8')
    lines = text.split('\n')
    entries: list[tuple[int, dict[str, Any]]] = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            entry = json.loads(line)
        except json.JSONDecodeError as exc:
            if number == len(lines):
                continue
            raise ValueError(f'line {number}: {exc}') from exc
        if isinstance(entry, dict):
            entries.append((number, entry))
    return entries


def _blocks(content: Any) -> list[dict[str, Any]]:
    if isinstance(content, str):
        return [{'type': 'text', 'text': content}]
    if isinstance(content, list):
        return [b for b in content if isinstance(b, dict)]
    return []


def _text(content: Any) -> str:
    return '\n'.join(str(b.get('text', '')) for b in _blocks(content) if b.get('type') == 'text')


def _role(entry: dict[str, Any]) -> str | None:
    if entry.get('type') != 'message':
        return None
    message = entry.get('message')
    return message.get('role') if isinstance(message, dict) else None


def _parent(entry: dict[str, Any], by_id: dict[str, dict[str, Any]], session_id: str) -> str | None:
    """Scoped id of the nearest user or assistant message above `entry`, skipping every other entry."""
    seen: set[str] = set()
    parent_id = entry.get('parentId')
    while isinstance(parent_id, str) and parent_id not in seen:
        seen.add(parent_id)
        parent = by_id.get(parent_id)
        if parent is None:
            return None
        if _role(parent) in TURN_ROLES:
            return f'{session_id}:{parent_id}'
        parent_id = parent.get('parentId')
    return None


def _is_tool_abort(result: dict[str, Any] | None) -> bool:
    return result is not None and bool(result.get('isError')) and _text(result.get('content')) == TOOL_ABORTED_TEXT


def _tool_aborted(message: dict[str, Any], results: dict[str, dict[str, Any]]) -> bool:
    """True when a call in this assistant message came back as an aborted tool result."""
    return any(
        b.get('type') == 'toolCall' and b.get('id') is not None and _is_tool_abort(results.get(str(b['id'])))
        for b in _blocks(message.get('content'))
    )


def _model(provider: Any, model: Any) -> str | None:
    return f'{provider}/{model}' if provider and model else None


def parse(path: Path, ctx: ParseContext) -> Iterator[Record]:
    entries = _read(path)
    head = next((e for _, e in entries if e.get('type') == 'session'), None)
    if head is None or not head.get('id'):
        raise ValueError('no session line with an id')
    session_id = str(head['id'])
    by_id = {str(e['id']): e for _, e in entries if e.get('id') is not None and e is not head}
    results: dict[str, dict[str, Any]] = {}
    for _, entry in entries:
        if _role(entry) == 'toolResult' and entry['message'].get('toolCallId'):
            results.setdefault(str(entry['message']['toolCallId']), entry['message'])

    turns: list[Turn] = []
    calls: list[ToolCall] = []
    current_model: str | None = None
    for line, entry in entries:
        if entry.get('type') == 'model_change':
            current_model = _model(entry.get('provider'), entry.get('modelId')) or current_model
            continue
        role = _role(entry)
        if role not in TURN_ROLES or entry.get('id') is None:
            continue
        message = entry['message']
        assistant = role == 'assistant'
        model = None
        if assistant:
            model = _model(message.get('provider'), message.get('model')) or current_model
        interrupted = assistant and (message.get('stopReason') == ABORTED or _tool_aborted(message, results))
        turn_id = f'{session_id}:{entry["id"]}'
        ts = _ts(entry.get('timestamp'))
        turns.append(
            Turn(
                source_session_id=session_id,
                source_turn_id=turn_id,
                seq=len(turns),
                role=str(role),
                ts=ts,
                text=_text(message.get('content')),
                interrupted=interrupted,
                model=model,
                parent_source_turn_id=_parent(entry, by_id, session_id),
                line=line,
                raw=entry,
            )
        )
        if not assistant:
            continue
        for block in _blocks(message.get('content')):
            if block.get('type') != 'toolCall' or block.get('id') is None:
                continue
            result = results.get(str(block['id']))
            output: str | None = None
            is_error: bool | None = None
            if result is not None:
                output = _text(result.get('content'))
                is_error = bool(result.get('isError'))
                if _is_tool_abort(result):
                    outcome = 'interrupted'
                else:
                    outcome = 'error' if is_error else 'ok'
            else:
                outcome = 'interrupted' if interrupted else 'unknown'
            calls.append(
                ToolCall(
                    source_turn_id=turn_id,
                    source_call_id=f'{session_id}:{block["id"]}',
                    name=str(block.get('name', '')),
                    input=block.get('arguments'),
                    output=output,
                    is_error=is_error,
                    outcome=outcome,
                    ts=ts,
                    line=line,
                )
            )

    first_model = next((t.model for t in turns if t.role == 'assistant' and t.model), None)
    version = head.get('version')
    yield Session(
        source_session_id=session_id,
        cwd=head.get('cwd'),
        model=first_model,
        started_at=_ts(head.get('timestamp')),
        meta={'version': version} if version is not None else None,
    )
    yield from turns
    yield from calls


def practice_action(name: str, value: object) -> tuple[str, str | None, str | None] | None:
    if name != 'bash' or not isinstance(value, dict):
        return None
    command = value.get('command')
    if not isinstance(command, str) or not command:
        return None
    return command, None, None
