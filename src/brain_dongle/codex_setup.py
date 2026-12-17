"""Prepare and safely install user-level Codex approval settings."""

import hashlib
import json
import os
import re
import shlex
import stat
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from brain_dongle import approval_setup


@dataclass
class Change:
    path: Path
    before: bytes | None
    after: bytes
    mode: int


def _safe_parents(path: Path) -> None:
    for parent in reversed(path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.getuid()):
            raise ValueError('unsafe parent directory')
        if info.st_mode & 0o022 and not (info.st_uid == 0 and info.st_mode & stat.S_ISVTX):
            raise ValueError('unsafe writable parent directory')


def read_file(path: Path) -> tuple[bytes | None, int]:
    _safe_parents(path)
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None, 0o600
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or before.st_uid != os.getuid() or before.st_nlink != 1:
            raise ValueError('unsafe file')
        content = stream.read()
        after = os.fstat(stream.fileno())
        current = path.lstat()
        identity = lambda info: (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_nlink,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )
        if identity(before) != identity(after) or identity(after) != identity(current):
            raise ValueError('file changed while reading')
    return content, stat.S_IMODE(before.st_mode)


def unique_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _owned(command: object, host: str, credential: Path, url: str) -> bool:
    if not isinstance(command, str):
        return False
    try:
        parts = shlex.split(command)
    except ValueError:
        return False
    if not parts or parts[0] != 'env' or parts[-2:] != ['approvals', 'hook']:
        return False
    values = {
        f'BDONGLE_APPROVAL_HOST={host}',
        f'BDONGLE_APPROVAL_TOKEN_FILE={credential}',
        f'BDONGLE_APPROVAL_URL={url}',
    }
    assignments = set(parts[1:-3])
    executable = parts[-3]
    return (
        values.issubset(assignments)
        and assignments - values <= {'BDONGLE_APPROVAL_EVIDENCE=1'}
        and len(assignments) == len(parts[1:-3])
        and executable.startswith('/nix/store/')
        and executable.endswith('/bin/bdongle')
    )


def prepare(home: Path, host: str, credential: Path, url: str, reviewer: bool) -> list[Change]:
    if not home.is_absolute() or home.resolve() != home:
        raise ValueError('unsafe Codex home path')
    if home.exists() and (not home.is_dir() or home.stat().st_uid != os.getuid()):
        raise ValueError('unsafe Codex home ownership')
    hook_path = home / 'hooks.json'
    config_path = home / 'config.toml'
    hook_before, hook_mode = read_file(hook_path)
    config_before, config_mode = read_file(config_path)
    try:
        data = json.loads(hook_before or b'{}', object_pairs_hook=unique_pairs)
        text = (config_before or b'').decode('utf-8')
        toml = tomllib.loads(text)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f'invalid or duplicate Codex config: {exc}') from exc
    if not isinstance(data, dict) or not isinstance(data.setdefault('hooks', {}), dict):
        raise TypeError('invalid hooks config')
    events = data['hooks']
    for event in ('PreToolUse', 'PermissionRequest'):
        entries = events.setdefault(event, [])
        if not isinstance(entries, list):
            raise TypeError('invalid hooks entries')
        command = approval_setup.hook_command(host, credential, url, event == 'PreToolUse')
        expected = {'type': 'command', 'command': command, 'timeout': 3}
        found = []
        for entry in entries:
            if (
                not isinstance(entry, dict)
                or entry.get('matcher') != 'Bash'
                or not isinstance(entry.get('hooks'), list)
            ):
                continue
            for hook in entry['hooks']:
                if isinstance(hook, dict) and (
                    hook.get('command') == command or _owned(hook.get('command'), host, credential, url)
                ):
                    found.append(hook)
        if len(found) > 1:
            raise ValueError(f'ambiguous owned {event} hooks')
        if found:
            found[0].update(expected)
        else:
            entries.append({'matcher': 'Bash', 'hooks': [expected]})
    hook_after = (json.dumps(data, indent=2) + '\n').encode()
    if hook_before is not None and json.loads(hook_before, object_pairs_hook=unique_pairs) == data:
        hook_after = hook_before
    if reviewer and toml.get('approvals_reviewer') != 'user':
        pattern = r'(?m)^([ \t]*approvals_reviewer[ \t]*=[ \t]*)["\'][^"\']*["\']'
        table = re.search(r'(?m)^\s*\[', text)
        limit = table.start() if table else len(text)
        root = text[:limit]
        match = re.search(pattern, root)
        if match:
            text = text[: match.start()] + match.group(1) + '"user"' + text[match.end() :]
        else:
            text = 'approvals_reviewer = "user"\n' + text
        expected_toml = dict(toml)
        expected_toml['approvals_reviewer'] = 'user'
        if tomllib.loads(text) != expected_toml:
            raise ValueError('cannot safely edit reviewer setting')
    return [
        Change(hook_path, hook_before, hook_after, hook_mode),
        Change(config_path, config_before, text.encode(), config_mode),
    ]


def apply(changes: list[Change]) -> int:
    count = 0
    for change in changes:
        if change.before == change.after:
            continue
        _safe_parents(change.path)
        change.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        _safe_parents(change.path)
        if change.before is not None:
            digest = hashlib.sha256(change.before).hexdigest()
            backup = change.path.with_name(change.path.name + '.backup-' + digest)
            try:
                fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            except FileExistsError:
                prior, backup_mode = read_file(backup)
                if prior != change.before or backup_mode != 0o600:
                    raise ValueError(f'backup exists with different contents: {backup}') from None
            else:
                with os.fdopen(fd, 'wb') as stream:
                    stream.write(change.before)
        fd, name = tempfile.mkstemp(prefix='.bdongle-', dir=change.path.parent)
        try:
            with os.fdopen(fd, 'wb') as stream:
                os.fchmod(stream.fileno(), change.mode)
                stream.write(change.after)
                stream.flush()
                os.fsync(stream.fileno())
            current, mode = read_file(change.path)
            if current != change.before or (current is not None and mode != change.mode):
                raise ValueError(f'concurrent edit detected: {change.path}')
            os.replace(name, change.path)
            written, _ = read_file(change.path)
            if written != change.after:
                raise ValueError(f'verification failed: {change.path}')
            count += 1
        finally:
            Path(name).unlink(missing_ok=True)
    return count
