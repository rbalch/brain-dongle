"""Check client and project evidence without guessing missing values."""

from pathlib import PurePosixPath
from typing import Any


def same_client(session: object, *claims: object) -> bool:
    if session is not None and (not isinstance(session, str) or not session.strip()):
        return False
    return all(value is None or value == session for value in claims)


def consistent(source: str, data: dict[str, Any], *folders: str | None) -> bool:
    if any(data.get(field, source) != source for field in ('client', 'source')):
        return False
    project = data.get('project')
    if project is None:
        return True
    if not isinstance(project, str) or not project.strip():
        return False
    root = PurePosixPath(project)
    if not root.is_absolute() or '..' in root.parts or str(root) != project:
        return False
    for folder in folders:
        if folder is not None:
            if not isinstance(folder, str) or not folder.strip():
                return False
            path = PurePosixPath(folder)
            if '..' in path.parts or not path.is_relative_to(root):
                return False
    return True


def same_transcript(session_path: object, *turn_paths: object) -> bool:
    """A growing transcript can change version while keeping its source path."""
    if not isinstance(session_path, str) or not session_path.strip() or not turn_paths:
        return False
    return all(path == session_path for path in turn_paths)
