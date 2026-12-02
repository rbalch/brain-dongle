"""Parse loop: run the parser module for each file's newest unparsed version and upsert its records."""

import importlib
import logging
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import psycopg

from brain_dongle import store
from brain_dongle.records import ParseContext

log = logging.getLogger(__name__)

PARSERS_PACKAGE = 'brain_dongle.parsers'


@dataclass
class ParseResult:
    files_parsed: int = 0
    parse_errors: int = 0


def _load(source: str) -> ModuleType | None:
    """The parser module for `source`, or None when there is none. Other import failures propagate."""
    name = f'{PARSERS_PACKAGE}.{source}'
    try:
        return importlib.import_module(name)
    except ModuleNotFoundError as exc:
        if exc.name == name:
            return None
        raise


def reset(conn: psycopg.Connection, source: str | None) -> None:
    """Delete one source's records (all sources when None) and clear its files' parse state."""
    with conn.transaction():
        if source is None:
            conn.execute('delete from tool_calls')
            conn.execute('delete from turns')
            conn.execute('delete from sessions')
            conn.execute('delete from shell_commands')
            conn.execute('update file_versions set parsed_at = null, parse_error = null')
            return
        conn.execute('delete from tool_calls where source = %s', (source,))
        conn.execute('delete from turns where source = %s', (source,))
        conn.execute('delete from sessions where source = %s', (source,))
        conn.execute(
            'delete from shell_commands where file_version_id in (select id from file_versions where source = %s)',
            (source,),
        )
        conn.execute('update file_versions set parsed_at = null, parse_error = null where source = %s', (source,))


def _parse_one(conn: psycopg.Connection, module: ModuleType, path: Path, ctx: ParseContext) -> None:
    with conn.transaction():
        if module.accepts(ctx.rel_path):
            store.upsert(conn, ctx, list(module.parse(path, ctx)))
        conn.execute('update file_versions set parsed_at = now() where id = %s', (ctx.file_version_id,))


def parse_pending(conn: psycopg.Connection, archive: Path) -> ParseResult:
    """Parse the newest version of every path that is unparsed and has no error. Failures stay per file."""
    result = ParseResult()
    rows = conn.execute(
        """
        select fv.id, fv.host, fv.source, fv.rel_path, rf.archive_path
        from file_versions fv
        join raw_files rf using (sha256)
        where fv.parsed_at is null and fv.parse_error is null
          and fv.id = (select max(n.id) from file_versions n
                       where n.host = fv.host and n.source = fv.source and n.rel_path = fv.rel_path)
        order by fv.id
        """
    ).fetchall()
    for version_id, host, source, rel_path, archive_path in rows:
        ctx = ParseContext(host=host, source=source, rel_path=rel_path, file_version_id=version_id)
        try:
            module = _load(source)
            if module is None:
                continue
            _parse_one(conn, module, archive / archive_path, ctx)
        except Exception as exc:
            log.exception('parsing %s/%s/%s failed', host, source, rel_path)
            result.parse_errors += 1
            conn.execute(
                'update file_versions set parse_error = %s where id = %s',
                (f'{type(exc).__name__}: {exc}'.replace('\x00', '\ufffd'), version_id),
            )
        else:
            result.files_parsed += 1
    return result
