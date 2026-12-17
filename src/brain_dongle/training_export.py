"""Publish a verified export as a private directory on a local filesystem."""

import ctypes
import errno
import hashlib
import os
import re
import shutil
import stat
from pathlib import Path
from uuid import uuid4

from psycopg import Connection

from brain_dongle.training_sets import SPLITS, TrainingError, encoded, verify

_LOCAL_FILESYSTEMS = frozenset(
    {
        'bcachefs',
        'btrfs',
        'ext2',
        'ext3',
        'ext4',
        'f2fs',
        'overlay',
        'ramfs',
        'tmpfs',
        'xfs',
        'zfs',
    }
)
_DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_MOUNT_ESCAPE = re.compile(r'\\([0-7]{3})')


def _mount_type(path: Path) -> str:
    # mountinfo escapes whitespace and backslashes. Match path components and
    # take the longest mount point, including bind mounts.
    matches = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        left, right = line.split(' - ', 1)
        mount = Path(_MOUNT_ESCAPE.sub(lambda match: chr(int(match[1], 8)), left.split()[4]))
        if path.is_relative_to(mount):
            matches.append((len(mount.parts), right.split()[0]))
    if not matches:
        raise TrainingError('cannot verify a local filesystem')
    depth = max(length for length, _ in matches)
    types = {kind for length, kind in matches if length == depth}
    if len(types) != 1:
        raise TrainingError('cannot verify a local filesystem')
    return types.pop()


def _exists(directory: int, name: str) -> bool:
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return True


def _git_marker(directory: int) -> bool:
    try:
        metadata = os.stat('.git', dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return False
    if not stat.S_ISDIR(metadata.st_mode):
        # Linked worktrees and submodules have a gitfile. Refuse symlinks too.
        return True
    fd = os.open('.git', _DIRECTORY, dir_fd=directory)
    try:
        # A checkout has HEAD; sandbox mount points can leave empty .git
        # directories in otherwise unrelated temporary paths.
        return _exists(fd, 'HEAD')
    finally:
        os.close(fd)


def _check_parent(directory: int) -> None:
    info = os.fstat(directory)
    mode = info.st_mode
    # Permit root-owned sticky directories such as /tmp, where another user
    # cannot replace our staging directory or any of our own path components.
    if info.st_uid not in (0, os.geteuid()) or (mode & 0o022 and not (mode & stat.S_ISVTX and info.st_uid == 0)):
        raise TrainingError('export parent permits unsafe writes')
    if _git_marker(directory) or all(_exists(directory, name) for name in ('HEAD', 'objects', 'refs')):
        raise TrainingError('export destination is inside a Git checkout')


def _open_parent(path: Path) -> int:
    if not path.name or '..' in path.parts:
        raise TrainingError('use a new export path without ..')
    parent = os.open('/', _DIRECTORY)
    try:
        _check_parent(parent)
        for component in path.parent.parts[1:]:
            try:
                directory = os.open(component, _DIRECTORY, dir_fd=parent)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise TrainingError('export parent is a symlink or a non-directory') from exc
                raise
            os.close(parent)
            parent = directory
            _check_parent(parent)
    except BaseException:
        os.close(parent)
        raise
    return parent


def _write_file(directory: int, name: str, content: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=directory)
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())


def _publish(directory: int, stage: str, name: str) -> None:
    # Linux renameat2 with RENAME_NOREPLACE atomically publishes the complete
    # directory and fails if another writer has reserved the destination.
    libc = ctypes.CDLL(None, use_errno=True)
    try:
        rename = libc.renameat2
    except AttributeError as exc:
        raise TrainingError('filesystem cannot publish an atomic private export') from exc
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    if rename(directory, os.fsencode(stage), directory, os.fsencode(name), 1) != 0:
        code = ctypes.get_errno()
        if code == errno.EEXIST:
            raise TrainingError('export destination already exists')
        raise OSError(code, os.strerror(code))


def _write(parent: int, path: Path, files: dict[str, bytes]) -> None:
    stage = f'.bdongle-export-{uuid4().hex}'
    os.mkdir(stage, 0o700, dir_fd=parent)
    try:
        fd = os.open(stage, _DIRECTORY, dir_fd=parent)
        try:
            os.fchmod(fd, 0o700)
            for name, content in files.items():
                _write_file(fd, name, content)
            os.fsync(fd)
        finally:
            os.close(fd)
        _check_parent(parent)
        if Path(os.readlink(f'/proc/self/fd/{parent}')) != path.parent:
            raise TrainingError('export parent changed during the write')
        if _mount_type(path.parent) not in _LOCAL_FILESYSTEMS:
            raise TrainingError('export needs a verified local filesystem')
        _publish(parent, stage, path.name)
    except BaseException:
        shutil.rmtree(stage, dir_fd=parent)
        raise


def export(conn: Connection, set_id: int, format_: str, path: Path) -> int:
    path = path.absolute()
    try:
        parent = _open_parent(path)
        try:
            if _exists(parent, path.name):
                raise TrainingError('export destination already exists')
            if _mount_type(path.parent) not in _LOCAL_FILESYSTEMS:
                raise TrainingError('export needs a verified local filesystem')
            with conn.transaction():
                manifest, digest, verified = verify(conn, set_id)
                files = {}
                split_manifest = {}
                for split in SPLITS:
                    records = []
                    entries = []
                    for member, approved in verified:
                        if member['split'] == split:
                            decision, chat = approved.records(member['group'])
                            record = decision if format_ == 'decision' else chat
                            if record is not None:
                                records.append(encoded(record) + b'\n')
                                entries.append(member)
                    content = b''.join(records)
                    files[f'{split}.jsonl'] = content
                    split_manifest[split] = {
                        'sha256': hashlib.sha256(content).hexdigest(),
                        'examples': entries,
                    }
                files['manifest.json'] = (
                    encoded(
                        {
                            **manifest,
                            'manifest_hash': digest,
                            'format': format_,
                            'files': split_manifest,
                        }
                    )
                    + b'\n'
                )
                _write(parent, path, files)
                return sum(len(item['examples']) for item in split_manifest.values())
        finally:
            os.close(parent)
    except OSError as exc:
        raise TrainingError('cannot write export; check the destination and local disk') from exc
