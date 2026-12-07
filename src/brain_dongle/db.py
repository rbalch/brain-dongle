"""Database connection and the plain-SQL migration runner (ADR-0001)."""

import re
from importlib import resources
from pathlib import Path
from typing import LiteralString, cast

import psycopg

MIGRATION_NAME = re.compile(r'^(\d{4}_[A-Za-z0-9_]+)\.sql$')


def connect(url: str, *, connect_timeout: int | None = None) -> psycopg.Connection:
    """Open an autocommit connection; callers open transactions explicitly."""
    if connect_timeout is None:
        return psycopg.connect(url, autocommit=True)
    return psycopg.connect(url, autocommit=True, connect_timeout=connect_timeout)


def default_migrations_dir() -> Path:
    return Path(str(resources.files('brain_dongle').joinpath('migrations')))


def migrate(conn: psycopg.Connection, migrations_dir: Path) -> list[str]:
    """Apply pending `NNNN_<slug>.sql` files in order, one transaction each. Returns versions applied."""
    conn.execute('create table if not exists schema_migrations (version text primary key, applied_at timestamptz)')
    done = {row[0] for row in conn.execute('select version from schema_migrations').fetchall()}
    applied: list[str] = []
    for path in sorted(Path(migrations_dir).iterdir()):
        match = MIGRATION_NAME.match(path.name)
        if match is None or match.group(1) in done:
            continue
        version = match.group(1)
        with conn.transaction():
            conn.execute(cast(LiteralString, path.read_text()))
            conn.execute('insert into schema_migrations (version, applied_at) values (%s, now())', (version,))
        applied.append(version)
    return applied
