"""A test-only parser for the `fake` source. A file is a JSON list of items; `kind` picks the record."""

import json
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path

from brain_dongle.records import ParseContext, Session, ShellCommand, ToolCall, Turn

CALLS: list[tuple[str, str]] = []  # (rel_path, file text) of every parse() call


def accepts(rel_path: str) -> bool:
    return rel_path.endswith('.json')


def parse(path: Path, ctx: ParseContext) -> Iterator[Session | Turn | ToolCall | ShellCommand]:
    text = path.read_text()
    CALLS.append((ctx.rel_path, text))
    for item in json.loads(text):
        kind = item['kind']
        if kind == 'boom':
            raise RuntimeError('boom')
        if kind == 'nulerr':
            raise ValueError('bad \x00 byte')
        if kind == 'session':
            yield Session(source_session_id=item['id'], parent_source_session_id=item.get('parent'))
        elif kind == 'turn':
            yield Turn(
                source_session_id=item['session'], source_turn_id=item['id'], seq=item.get('seq', 0), role='user'
            )
        elif kind == 'call':
            yield ToolCall(source_turn_id=item['turn'], source_call_id=item['id'], name='Bash')
        elif kind == 'command':
            ts = datetime.fromisoformat(item.get('ts', '2026-12-01T00:00:00+00:00'))
            yield ShellCommand(source_command_id=item['id'], ts=ts, command=item.get('command', 'ls'))
