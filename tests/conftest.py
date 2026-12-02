import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest
from psycopg.conninfo import conninfo_to_dict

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


@pytest.fixture
def db() -> Iterator[psycopg.Connection]:
    url = os.environ.get('BDONGLE_TEST_DATABASE_URL', DEFAULT_TEST_URL)
    assert_test_db(url)
    with connect(url) as conn:
        conn.execute('drop schema if exists public cascade')
        conn.execute('create schema public')
        migrate(conn, default_migrations_dir())
        yield conn


@pytest.fixture
def migrations_dir() -> Path:
    return default_migrations_dir()
