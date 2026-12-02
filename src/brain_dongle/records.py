"""Record dataclasses parsers yield. Parsers never set source, host or file_version_id; `store.upsert` does."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True, kw_only=True)
class ParseContext:
    host: str
    source: str
    rel_path: str
    file_version_id: int


@dataclass(frozen=True, kw_only=True)
class Session:
    source_session_id: str
    cwd: str | None = None
    git_branch: str | None = None
    model: str | None = None
    title: str | None = None
    started_at: datetime | None = None
    ended_at: datetime | None = None
    parent_source_session_id: str | None = None
    meta: dict[str, Any] | None = None


@dataclass(frozen=True, kw_only=True)
class Turn:
    source_session_id: str
    source_turn_id: str
    seq: int
    role: str
    ts: datetime | None = None
    text: str | None = None
    interrupted: bool = False
    model: str | None = None
    parent_source_turn_id: str | None = None
    line: int | None = None
    raw: Any = None


@dataclass(frozen=True, kw_only=True)
class ToolCall:
    source_turn_id: str
    source_call_id: str
    name: str
    input: Any = None
    output: str | None = None
    is_error: bool | None = None
    outcome: str = 'unknown'
    denied_by: str | None = None
    ts: datetime | None = None
    line: int | None = None


@dataclass(frozen=True, kw_only=True)
class ShellCommand:
    source_command_id: str
    ts: datetime
    command: str
    duration_ms: int | None = None
    exit_code: int | None = None
    cwd: str | None = None
    shell_session: str | None = None
    hostname: str | None = None
    deleted_at: datetime | None = None


Record = Session | Turn | ToolCall | ShellCommand
