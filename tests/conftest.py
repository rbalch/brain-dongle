import os
import secrets
import sys
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from brain_dongle.db import connect, default_migrations_dir, migrate

DEFAULT_TEST_URL = 'postgresql:///braindongle_test'


def assert_test_db(url: str) -> None:
    """Refuse any database whose name does not end in `_test`."""
    try:
        name = str(conninfo_to_dict(url).get('dbname') or '')
    except psycopg.ProgrammingError as exc:
        # Fail closed: a URL libpq cannot parse is never trusted to name a test database.
        raise pytest.UsageError(f'refusing to use an unparseable database URL: {exc}') from exc
    if not name.endswith('_test'):
        raise pytest.UsageError(f'refusing to use database {name!r}: the name must end in _test')


def base_url() -> str:
    url = os.environ.get('BDONGLE_TEST_DATABASE_URL', DEFAULT_TEST_URL)
    assert_test_db(url)
    return url


def schema_url(schema: str) -> str:
    """The test database URL with `search_path` pinned to `schema` on every connection made from it."""
    return make_conninfo(base_url(), options=f'-csearch_path={schema}')


def reset_schema(conn: psycopg.Connection) -> None:
    """Recreate the connection's current (per-session test) schema, never `public`."""
    row = conn.execute('select current_schema()').fetchone()
    assert row is not None
    name = row[0]
    assert name.startswith('t_'), f'refusing to reset schema {name!r}'
    conn.execute(sql.SQL('drop schema if exists {} cascade').format(sql.Identifier(name)))
    conn.execute(sql.SQL('create schema {}').format(sql.Identifier(name)))


def _drop_stale_schemas(admin: psycopg.Connection) -> None:
    """Drop `t_*` schemas whose creation stamp (the schema comment, epoch seconds) is over a day old."""
    rows = admin.execute(
        "select nspname, obj_description(oid, 'pg_namespace') from pg_namespace where nspname like 't\\_%'"
    ).fetchall()
    for name, stamp in rows:
        if stamp and stamp.isdigit() and int(stamp) < time.time() - 86400:
            admin.execute(sql.SQL('drop schema if exists {} cascade').format(sql.Identifier(name)))


@pytest.fixture(scope='session')
def test_schema() -> Iterator[str]:
    """One schema per pytest session, so parallel checkouts never share tables."""
    name = f't_{os.getpid()}_{secrets.token_hex(3)}'
    with connect(base_url()) as admin:
        _drop_stale_schemas(admin)
        admin.execute(sql.SQL('create schema {}').format(sql.Identifier(name)))
        admin.execute(
            sql.SQL('comment on schema {} is {}').format(sql.Identifier(name), sql.Literal(str(int(time.time()))))
        )
    yield name
    with connect(base_url()) as admin:
        admin.execute(sql.SQL('drop schema if exists {} cascade').format(sql.Identifier(name)))


@pytest.fixture
def db(test_schema: str) -> Iterator[psycopg.Connection]:
    with connect(schema_url(test_schema)) as conn:
        reset_schema(conn)
        migrate(conn, default_migrations_dir())
        yield conn


@pytest.fixture
def migrations_dir() -> Path:
    return default_migrations_dir()


@dataclass
class CliEnv:
    url: str
    root: Path
    config: Path

    @property
    def inbox(self) -> Path:
        return self.root / 'inbox'

    @property
    def archive(self) -> Path:
        return self.root / 'archive'


@pytest.fixture
def cli_env(db: psycopg.Connection, test_schema: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> CliEnv:
    """Point `bdongle` at the test database and a tmp config; callers write files under `inbox`."""
    url = schema_url(test_schema)
    config = tmp_path / 'config.toml'
    monkeypatch.setenv('BDONGLE_DATABASE_URL', url)
    monkeypatch.setenv('BDONGLE_CONFIG', str(config))
    env = CliEnv(url=url, root=tmp_path, config=config)
    env.inbox.mkdir()
    return env


@pytest.fixture
def fake_parser(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Install tests/fakeparser.py as `brain_dongle.parsers.fake` and reset its call log."""
    from tests import fakeparser

    fakeparser.CALLS.clear()
    monkeypatch.setitem(sys.modules, 'brain_dongle.parsers.fake', fakeparser)
    return fakeparser
