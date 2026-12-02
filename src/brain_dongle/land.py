"""Land an inbox tree: every file by content hash into raw_files, file_versions and the archive.

The inbox is only read. Archive files are written once (temp file, fsync, link into place) and never replaced.
Collected content is untrusted: it is hashed and copied, never opened as anything else except `_ship.json`.
"""

import hashlib
import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import psycopg
from psycopg.types.json import Jsonb

log = logging.getLogger(__name__)

SOURCE_NAME = re.compile(r'^[a-z][a-z0-9_]*$')
SHIP_FILE = '_ship.json'
TMP_DIR = '.tmp'


@dataclass
class LandResult:
    files_landed: int = 0
    errors: list[str] = field(default_factory=list)  # malformed heartbeats; they count as parse errors
    land_errors: list[str] = field(default_factory=list)  # files or dirs that could not be landed; the run fails


def _fsync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open('rb') as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return digest.hexdigest()


def _copy_hashing(src: Path, tmp_dir: Path) -> tuple[Path, str, int]:
    """Copy `src` to a temp file in `tmp_dir` in one read; return (temp path, sha256, size)."""
    digest = hashlib.sha256()
    size = 0
    fd, tmp_name = tempfile.mkstemp(dir=tmp_dir, prefix='land-')
    try:
        with os.fdopen(fd, 'wb') as out, src.open('rb') as f:
            while chunk := f.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
                size += len(chunk)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        Path(tmp_name).unlink(missing_ok=True)
        raise
    return Path(tmp_name), digest.hexdigest(), size


def _place(tmp: Path, archive: Path, sha: str) -> None:
    """Move a finished temp file to archive/<sha[:2]>/<sha> unless it is already there. Never overwrites."""
    final = archive / sha[:2] / sha
    final.parent.mkdir(exist_ok=True)
    if not final.exists():
        try:
            os.link(tmp, final)  # fails if `final` appeared meanwhile, so it is never overwritten
        except FileExistsError:
            pass
        _fsync_dir(final.parent)
    tmp.unlink()


def _land_file(conn: psycopg.Connection, archive: Path, host: str, source: str, rel_path: str, src: Path) -> bool:
    rel_path.encode('utf-8')  # a name that is not valid UTF-8 cannot be stored; raise before any copy
    first = _sha256(src)
    seen = conn.execute(
        'select 1 from file_versions where host = %s and source = %s and rel_path = %s and sha256 = %s',
        (host, source, rel_path, first),
    ).fetchone()
    if seen is not None:
        return False  # unchanged: no temp copy, no fsync
    tmp, sha, size = _copy_hashing(src, archive / TMP_DIR)  # the copy's hash is the one stored
    try:
        with conn.transaction():
            conn.execute(
                'insert into raw_files (sha256, size, archive_path) values (%s, %s, %s) on conflict do nothing',
                (sha, size, f'{sha[:2]}/{sha}'),
            )
            _place(tmp, archive, sha)
            conn.execute(
                'insert into file_versions (host, source, rel_path, sha256) values (%s, %s, %s, %s) '
                'on conflict do nothing',
                (host, source, rel_path, sha),
            )
        return True
    finally:
        tmp.unlink(missing_ok=True)


def _land_ship(conn: psycopg.Connection, host: str, path: Path) -> None:
    data = json.loads(path.read_text())
    if not isinstance(data, dict):
        raise TypeError('heartbeat must be a JSON object')
    shipped_at = datetime.fromisoformat(data['shipped_at'])
    if shipped_at.tzinfo is None:
        raise ValueError('shipped_at has no timezone')
    sources = data.get('sources')
    if not isinstance(sources, dict):
        raise TypeError('sources must be an object')
    version = data.get('shipper_version')
    if version is not None and not isinstance(version, str):
        raise ValueError('shipper_version must be a string')
    with conn.transaction():  # a savepoint: a value the database rejects must not abort anything else
        conn.execute(
            'insert into ships (host, shipped_at, shipper_version, sources) '
            'values (%s, %s, %s, %s) on conflict do nothing',
            (host, shipped_at, version, Jsonb(sources)),
        )


def _is_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()


def _clear_tmp(archive: Path) -> None:
    """Drop temp files a killed run left behind. They are never content."""
    tmp_dir = archive / TMP_DIR
    tmp_dir.mkdir(exist_ok=True)
    for stale in tmp_dir.iterdir():
        if stale.is_file() or stale.is_symlink():
            stale.unlink()


def land(conn: psycopg.Connection, inbox: Path, archive: Path, result: LandResult | None = None) -> LandResult:
    """Walk inbox/<host>/<source>/** and land what is new.

    Pass `result` to keep the counts if landing raises. A file or directory that cannot be read or landed is logged and recorded in `land_errors`;
    landing goes on with everything else. Raises only on what stops landing as a whole.
    """
    archive.mkdir(parents=True, exist_ok=True)
    _clear_tmp(archive)
    result = result if result is not None else LandResult()

    def fail(path: object, exc: BaseException) -> None:
        log.error('landing %s failed: %s: %s', path, type(exc).__name__, exc)
        result.land_errors.append(f'{path!s}: {type(exc).__name__}: {exc}')

    def subdirs(path: Path) -> list[Path]:
        try:
            return sorted(p for p in path.iterdir() if _is_dir(p))
        except OSError as exc:
            fail(path, exc)
            return []

    for host_dir in subdirs(inbox):
        host = host_dir.name
        ship = host_dir / SHIP_FILE
        try:
            has_ship = ship.is_file() and not ship.is_symlink()
        except OSError as exc:
            fail(ship, exc)
            has_ship = False
        if has_ship:
            try:
                _land_ship(conn, host, ship)
            except OSError as exc:
                fail(ship, exc)
            except (ValueError, KeyError, TypeError, psycopg.Error) as exc:  # includes json.JSONDecodeError
                result.errors.append(f'{host}/{SHIP_FILE}: {type(exc).__name__}: {exc}')
        for source_dir in subdirs(host_dir):
            source = source_dir.name
            if not SOURCE_NAME.match(source):
                log.warning(
                    'skipping source directory %s/%s: name does not match %s', host, source, SOURCE_NAME.pattern
                )
                continue
            for dirpath, dirnames, filenames in os.walk(source_dir, onerror=lambda exc: fail(exc.filename, exc)):
                dirnames.sort()
                for name in sorted(filenames):
                    path = Path(dirpath) / name
                    try:
                        if path.is_symlink() or not path.is_file():
                            continue
                        rel_path = path.relative_to(source_dir).as_posix()
                        if _land_file(conn, archive, host, source, rel_path, path):
                            result.files_landed += 1
                    except Exception as exc:
                        log.exception('landing %s failed', path)
                        result.land_errors.append(f'{path!s}: {type(exc).__name__}: {exc}')
    return result
