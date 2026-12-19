"""Run PostgreSQL in a private directory for a single pytest controller."""

import os
import shutil
import signal
import subprocess
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from threading import current_thread, main_thread
from typing import BinaryIO

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

from brain_dongle.db import connect

PORT = 5432
DATABASE = 'braindongle_test'
INIT_TIMEOUT = 30
START_TIMEOUT = 15
STOP_TIMEOUT = 15


@contextmanager
def defer_interrupt() -> Generator[None]:
    """Finish registering a resource before acting on Ctrl-C."""
    if current_thread() is not main_thread():
        yield
        return

    interrupted = False

    def defer(_signum, _frame):
        nonlocal interrupted
        interrupted = True

    previous = signal.signal(signal.SIGINT, defer)
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        if interrupted:
            signal.raise_signal(signal.SIGINT)


class PostgresCluster:
    def __init__(self, directory: Path):
        self.directory = directory
        self.data = directory / 'data'
        self.socket = directory / 'socket'
        self.log = directory / 'postgres.log'
        self.process: subprocess.Popen[bytes] | None = None
        self.initializing = False

    def _launch(self, args: list[str], log: BinaryIO) -> subprocess.Popen[bytes]:
        # Keep the server out of the terminal's process group. The controller
        # sends a fast shutdown once pytest and xdist have finished cleanup.
        with defer_interrupt():
            self.process = subprocess.Popen(args, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        return self.process

    def start(self) -> str:
        initdb = shutil.which('initdb')
        postgres = shutil.which('postgres')
        if initdb is None or postgres is None:
            raise pytest.UsageError('local test database requires initdb and postgres. Run nix develop.')

        self.socket.mkdir(mode=0o700)
        try:
            self.initializing = True
            with self.log.open('wb') as output:
                init = self._launch(
                    [
                        initdb,
                        '-D',
                        str(self.data),
                        '--username=postgres',
                        '--auth-local=trust',
                        '--auth-host=reject',
                        '--locale=C',
                        '--encoding=UTF8',
                        '--no-sync',
                    ],
                    output,
                )
                if init.wait(timeout=INIT_TIMEOUT) != 0:
                    raise pytest.UsageError(self.log.read_text(errors='replace').strip())
                self.initializing = False
                server = self._launch(
                    [
                        postgres,
                        '-D',
                        str(self.data),
                        '-k',
                        str(self.socket),
                        '-h',
                        '',
                        '-p',
                        str(PORT),
                        '-F',
                        '-c',
                        'unix_socket_permissions=0700',
                    ],
                    output,
                )
            admin_url = make_conninfo(
                host=str(self.socket),
                port=PORT,
                user='postgres',
                dbname='postgres',
                options='-c statement_timeout=15000',
            )
            self._create_database(server, admin_url)
            url = make_conninfo(host=str(self.socket), port=PORT, user='postgres', dbname=DATABASE)
            with connect(make_conninfo(url, options='-c statement_timeout=15000'), connect_timeout=2) as db:
                db.execute('create extension vector with schema public')
            return url
        except (OSError, subprocess.TimeoutExpired, psycopg.Error) as exc:
            raise pytest.UsageError(f'could not prepare disposable PostgreSQL: {exc}') from None

    def _create_database(self, server: subprocess.Popen[bytes], url: str) -> None:
        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and server.poll() is None:
            try:
                admin = connect(url, connect_timeout=2)
            except psycopg.OperationalError:
                time.sleep(0.05)
                continue
            with admin:
                row = admin.execute(
                    "select current_setting('server_version_num'), current_setting('data_directory')"
                ).fetchone()
                if row is None or int(row[0]) // 10000 != 18 or Path(row[1]).resolve() != self.data:
                    raise pytest.UsageError('expected PostgreSQL 18 in the disposable test directory')
                admin.execute('create database braindongle_test')
            return
        log = self.log.read_text(errors='replace').strip()
        raise pytest.UsageError(f'disposable PostgreSQL failed to start\n{log}')

    def close(self) -> None:
        process = self.process
        if process is not None and process.poll() is None:
            try:
                # Let initdb finish its own child processes if setup was interrupted.
                # SIGINT requests a fast, orderly shutdown from a running postmaster.
                if not self.initializing:
                    process.send_signal(signal.SIGINT)
                process.wait(timeout=STOP_TIMEOUT)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise pytest.UsageError(f'PostgreSQL did not stop. Inspect {self.directory}') from exc
        shutil.rmtree(self.directory)


def clear_libpq_environment(environment: pytest.MonkeyPatch) -> None:
    """Give the disposable cluster and its clients only the connection settings we supply."""
    for key in tuple(os.environ):
        if key.startswith('PG'):
            environment.delenv(key)
