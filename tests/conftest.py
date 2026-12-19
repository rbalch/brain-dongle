import os
import secrets
import sys
import tempfile
import time
from collections.abc import Generator, Iterator
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo
from xdist.workermanage import WorkerController

from brain_dongle.db import connect, default_migrations_dir, migrate
from tests.postgres_cluster import PostgresCluster, clear_libpq_environment, defer_interrupt

_local_database_url: str | None = None


def pytest_configure(config: pytest.Config) -> None:
    global _local_database_url
    workerinput = getattr(config, 'workerinput', None)
    local_url = None if workerinput is None else workerinput.get('local_database_url')
    if local_url is None and 'BDONGLE_TEST_DATABASE_URL' in os.environ:
        assert_test_db(os.environ['BDONGLE_TEST_DATABASE_URL'])
        return

    environment = pytest.MonkeyPatch()
    config.add_cleanup(environment.undo)
    clear_libpq_environment(environment)
    if workerinput is None:
        with defer_interrupt():
            # Use a short path even if TMPDIR points into a deep directory.
            cluster = PostgresCluster(Path(tempfile.mkdtemp(prefix='bd-pg-', dir='/tmp')).resolve())
            config.add_cleanup(cluster.close)
        local_url = cluster.start()
    if local_url is None:
        raise pytest.UsageError('the pytest controller did not supply a local test database')
    socket = Path(str(conninfo_to_dict(local_url)['host']))
    environment.setenv('PGHOST', str(socket))
    # CLI fixtures supply their own test config and schema URL. Give unconfigured
    # calls an empty config and keep their libpq defaults on the private socket.
    environment.setenv('BDONGLE_CONFIG', str(socket.parent / 'config.toml'))
    environment.delenv('BDONGLE_DATABASE_URL', raising=False)
    _local_database_url = local_url


@pytest.hookimpl(optionalhook=True)
def pytest_configure_node(node: WorkerController) -> None:
    if _local_database_url is not None:
        node.workerinput['local_database_url'] = _local_database_url


def pytest_unconfigure() -> None:
    global _local_database_url
    _local_database_url = None


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    """Escape lone surrogates in captured output so an xdist worker can send the report (execnet needs UTF-8).

    Tests that feed non-UTF-8 file names log them, and a surrogate in a report kills the worker.
    """
    report = yield
    report.sections = [
        (title, text.encode('utf-8', 'backslashreplace').decode('utf-8')) for title, text in report.sections
    ]
    return report


def assert_test_db(url: str) -> None:
    """Refuse any database whose name does not end in `_test`."""
    try:
        name = str(conninfo_to_dict(url).get('dbname') or '')
    except psycopg.ProgrammingError:
        raise pytest.UsageError('refusing to use an unparseable test database URL') from None
    if not name.endswith('_test'):
        raise pytest.UsageError('refusing to use a database whose name does not end in _test')


def base_url() -> str:
    url = _local_database_url if _local_database_url is not None else os.environ.get('BDONGLE_TEST_DATABASE_URL')
    if url is None:
        raise pytest.UsageError('pytest did not configure a test database')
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
    _stamp(conn, name)


def _stamp(conn: psycopg.Connection, name: str) -> None:
    """Record the schema's creation time so `_drop_stale_schemas` can sweep it if a worker dies."""
    conn.execute(sql.SQL('comment on schema {} is {}').format(sql.Identifier(name), sql.Literal(str(int(time.time())))))


def _drop_stale_schemas(admin: psycopg.Connection) -> None:
    """Drop `t_*` schemas whose creation stamp (the schema comment, epoch seconds) is over a day old."""
    rows = admin.execute(
        "select nspname, obj_description(oid, 'pg_namespace') from pg_namespace where nspname like 't\\_%'"
    ).fetchall()
    for name, stamp in rows:
        if stamp and stamp.isdigit() and int(stamp) < time.time() - 86400:
            try:
                admin.execute(sql.SQL('drop schema if exists {} cascade').format(sql.Identifier(name)))
            except psycopg.Error:
                pass  # another xdist worker dropped it first; it is gone either way


def _new_schema() -> str:
    """Create a stamped `t_*` schema and return its name. The pid keeps xdist workers apart."""
    name = f't_{os.getpid()}_{secrets.token_hex(3)}'
    with connect(base_url()) as admin:
        admin.execute(sql.SQL('create schema {}').format(sql.Identifier(name)))
        _stamp(admin, name)
    return name


def _drop_schema(name: str) -> None:
    assert name.startswith('t_'), f'refusing to drop schema {name!r}'
    with connect(base_url()) as admin:
        admin.execute(sql.SQL('drop schema if exists {} cascade').format(sql.Identifier(name)))


@pytest.fixture(scope='session')
def test_schema() -> Iterator[str]:
    """One migrated schema per pytest session (per xdist worker), so parallel runs never share tables."""
    with connect(base_url()) as admin:
        _drop_stale_schemas(admin)
    name = _new_schema()
    with connect(schema_url(name)) as conn:
        migrate(conn, default_migrations_dir())
    yield name
    _drop_schema(name)


@pytest.fixture(scope='session')
def _truncate_all(test_schema: str) -> sql.Composed:
    """One TRUNCATE over every table the migrations made, bar `schema_migrations` (no migration seeds rows)."""
    with connect(schema_url(test_schema)) as conn:
        rows = conn.execute(
            "select tablename from pg_tables where schemaname = current_schema() and tablename <> 'schema_migrations'"
            ' order by tablename'
        ).fetchall()
    assert rows, 'the migrated test schema has no tables'
    tables = sql.SQL(', ').join(sql.Identifier(test_schema, r[0]) for r in rows)
    return sql.SQL('truncate {} restart identity cascade').format(tables)


@pytest.fixture
def db(test_schema: str, _truncate_all: sql.Composed) -> Iterator[psycopg.Connection]:
    """The session's migrated schema, emptied. Tests on it must not change DDL; use `fresh_db` for that."""
    with connect(schema_url(test_schema)) as conn:
        conn.execute(_truncate_all)
        yield conn


@pytest.fixture(scope='session')
def fresh_schema() -> Iterator[str]:
    """A second per-session schema that `fresh_db` rebuilds for every test, apart from the shared one."""
    name = _new_schema()
    yield name
    _drop_schema(name)


@pytest.fixture
def fresh_db(fresh_schema: str) -> Iterator[psycopg.Connection]:
    """A schema dropped, recreated and migrated for this test alone: for tests that reset it or change DDL."""
    with connect(schema_url(fresh_schema)) as conn:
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
