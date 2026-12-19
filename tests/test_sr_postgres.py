"""Acceptance checks for a disposable PostgreSQL server per pytest invocation."""

import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from stat import S_IMODE

import pytest

from tests.conftest import base_url

HERE = Path(__file__).resolve()
ROOT = HERE.parent.parent

local_cluster = pytest.mark.skipif(
    'BDONGLE_TEST_DATABASE_URL' in os.environ or any(shutil.which(tool) is None for tool in ('initdb', 'postgres')),
    reason='requires the local PostgreSQL test cluster',
)


@pytest.mark.parametrize('case', [0, 1])
def test_probe(case, request):
    directory = os.environ.get('SR09_PROBE')
    if not directory:
        pytest.skip('nested probe only')
    db = request.getfixturevalue('db')
    test_schema = request.getfixturevalue('test_schema')
    if os.environ.get('SR09_OVERRIDE_PROBE'):
        assert db.execute('select 1').fetchone() == (1,)
        return
    row = db.execute(
        "select current_setting('server_version_num'), current_setting('data_directory'), "
        "current_setting('unix_socket_directories'), current_setting('listen_addresses'), "
        'pg_postmaster_start_time()::text, '
        '(select count(*) from pg_extension e join pg_namespace n on n.oid = e.extnamespace '
        "where e.extname = 'vector' and n.nspname = 'public'), pg_backend_pid()"
    ).fetchone()
    assert row is not None
    version, data, socket, listen, identity, vector, pid = row
    assert os.environ.get('PGHOST') == socket
    assert 'BDONGLE_DATABASE_URL' not in os.environ
    assert Path(os.environ['BDONGLE_CONFIG']).parent == Path(socket).parent
    record = {
        'version': version,
        'data': data,
        'socket': socket,
        'listen': listen,
        'identity': identity,
        'vector': vector,
        'pid': pid,
        'schema': test_schema,
        'worker': os.environ.get('PYTEST_XDIST_WORKER', 'serial'),
    }
    record['postmaster'] = int((Path(data) / 'postmaster.pid').read_text().splitlines()[0])
    temporary = Path(directory, f'{case}.tmp')
    temporary.write_text(json.dumps(record))
    temporary.replace(Path(directory, f'{case}.json'))
    if os.environ.get('SR09_WAIT'):
        deadline = time.monotonic() + 30
        while not Path(directory, 'release').exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        assert Path(directory, 'release').exists()
    assert not os.environ.get('SR09_FAIL')


def launch(directory, *args, extra=None):
    env = os.environ.copy()
    env.pop('BDONGLE_TEST_DATABASE_URL', None)
    env['SR09_PROBE'] = str(directory)
    if not extra or 'SR09_OVERRIDE_PROBE' not in extra:
        env.update(
            PGHOST='/nonexistent/sr09-socket',
            PGHOSTADDR='not-an-ip',
            PGCONNECT_TIMEOUT='2',
            BDONGLE_DATABASE_URL='postgresql:///braindongle_test?host=/nonexistent/sr09-socket',
            BDONGLE_CONFIG='/nonexistent/sr09-config',
        )
    if extra:
        env.update(extra)
    return subprocess.Popen(
        [sys.executable, '-m', 'pytest', '-q', str(HERE) + '::test_probe', *args],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )


def ready(directory, proc, count=2):
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        files = list(directory.glob('*.json'))
        if len(files) >= count:
            return [json.loads(file.read_text()) for file in files]
        if proc.poll() is not None:
            output, _ = finish(proc)
            pytest.fail(f'nested pytest exited before it was ready\n{output}')
        time.sleep(0.05)
    pytest.fail(f'nested pytest did not become ready: {directory}')


def finish(proc):
    try:
        return proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise


def cleaned(records):
    for record in records:
        with pytest.raises(ProcessLookupError):
            os.kill(record['postmaster'], 0)
        assert not Path(record['data']).exists()
        assert not Path(record['socket']).exists()
        assert not Path(record['data']).parent.exists()


@local_cluster
def test_overlapping_runs(tmp_path):
    first, second = tmp_path / 'first', tmp_path / 'second'
    first.mkdir()
    second.mkdir()
    one = launch(first, '-n', '2', extra={'SR09_WAIT': '1'})
    two = launch(second, extra={'SR09_WAIT': '1'})
    try:
        a = ready(first, one)
        # Serial runs need the first case released before they can reach the second.
        b = ready(second, two, 1)
        assert len({r['identity'] for r in a}) == 1
        assert len({r['schema'] for r in a}) == 2
        assert len({r['worker'] for r in a}) == 2
        assert a[0]['identity'] != b[0]['identity']
        assert a[0]['data'] != b[0]['data']
        assert a[0]['socket'] != b[0]['socket']
        assert len({r['postmaster'] for r in a}) == 1
        assert a[0]['postmaster'] != b[0]['postmaster']
        for record in a + b:
            assert int(record['version']) // 10000 == 18
            assert record['vector'] == 1
            assert record['listen'] == ''
            assert Path(record['data']).is_dir()
            data = Path(record['data'])
            socket = Path(record['socket'])
            assert data.parent == socket.parent
            assert S_IMODE(data.parent.stat().st_mode) == 0o700
            assert any(path.is_socket() for path in socket.glob('.s.PGSQL.*'))
        (first / 'release').touch()
        (second / 'release').touch()
        output1, _ = finish(one)
        output2, _ = finish(two)
        assert one.returncode == 0, output1
        assert two.returncode == 0, output2
        cleaned(a + b)
    finally:
        for proc in (one, two):
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGINT)
                finish(proc)


@local_cluster
def test_failure_and_interrupt_cleanup(tmp_path):
    for mode in ('failure', 'interrupt'):
        directory = tmp_path / mode
        directory.mkdir()
        extra = {'SR09_FAIL': '1'} if mode == 'failure' else {'SR09_WAIT': '1'}
        proc = launch(directory, extra=extra)
        try:
            records = ready(directory, proc, 1)
            if mode == 'interrupt':
                os.kill(proc.pid, signal.SIGINT)
            output, _ = finish(proc)
            assert proc.returncode == (2 if mode == 'interrupt' else 1), output
            cleaned(records)
        finally:
            if proc.poll() is None:
                os.killpg(proc.pid, signal.SIGINT)
                finish(proc)


def test_override_does_not_launch(tmp_path):
    fake = tmp_path / 'fake'
    fake.mkdir()
    marker = tmp_path / 'unexpected-launch'
    for command in ('initdb', 'postgres', 'pg_ctl', 'createdb', 'psql'):
        path = fake / command
        path.write_text(
            f'#!{sys.executable}\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\nraise SystemExit(99)\n'
        )
        path.chmod(0o755)
    proc = launch(
        tmp_path,
        extra={
            'BDONGLE_TEST_DATABASE_URL': base_url(),
            'PATH': f'{fake}:{os.environ["PATH"]}',
            'SR09_OVERRIDE_PROBE': '1',
        },
    )
    output, _ = finish(proc)
    assert proc.returncode == 0, output
    assert not marker.exists()


def test_invalid_override_rejected(tmp_path):
    secret = 'sr09-secret-value'
    for url in (
        '',
        f'postgresql://user:{secret}@/production?host=/nonexistent/sr09-socket',
        f'postgresql://user:{secret}@/braindongle_test?bad-option=1',
    ):
        proc = launch(tmp_path, extra={'BDONGLE_TEST_DATABASE_URL': url})
        output, _ = finish(proc)
        assert proc.returncode != 0
        assert secret not in output
        assert 'refusing to use' in output


@local_cluster
def test_walkthrough(tmp_path):
    proc = launch(tmp_path, '-n', '2')
    output, _ = finish(proc)
    assert proc.returncode == 0, output
    records = [json.loads(path.read_text()) for path in tmp_path.glob('*.json')]
    assert len(records) == 2
    assert len({r['identity'] for r in records}) == 1
    assert len({r['worker'] for r in records}) == 2
    assert len({r['schema'] for r in records}) == 2
    assert all(int(r['version']) // 10000 == 18 and r['vector'] == 1 for r in records)
    cleaned(records)
    print('PostgreSQL 18; vector available; 1 server, 2 workers, 2 schemas; cluster removed')


def test_missing_tools_fail_closed(tmp_path):
    proc = launch(tmp_path, extra={'PATH': str(tmp_path)})
    output, _ = finish(proc)
    assert proc.returncode != 0
    assert 'initdb' in output.lower()


@local_cluster
def test_bootstrap_failure_stops_started_server(tmp_path):
    fake = tmp_path / 'bin'
    fake.mkdir()
    path = fake / 'postgres'
    report = tmp_path / 'startup'
    real_postgres = shutil.which('postgres')
    path.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        'from pathlib import Path\n'
        "if '-D' in sys.argv:\n"
        f'    Path({str(report)!r}).write_text(json.dumps({{\n'
        "        'data': sys.argv[sys.argv.index('-D') + 1],\n"
        "        'socket': sys.argv[sys.argv.index('-k') + 1],\n"
        "        'postmaster': os.getpid(),\n"
        '    }))\n'
        f'    os.execv({real_postgres!r}, [{real_postgres!r}, *sys.argv[1:], "-c", "default_transaction_read_only=on"])\n'
        f'os.execv({real_postgres!r}, [{real_postgres!r}, *sys.argv[1:]])\n'
    )
    path.chmod(0o755)
    proc = launch(tmp_path, extra={'PATH': f'{fake}:{os.environ["PATH"]}'})
    output, _ = finish(proc)
    assert proc.returncode != 0, output
    assert 'read-only transaction' in output, output
    cleaned([json.loads(report.read_text())])


def test_failed_stop_keeps_directory(tmp_path, monkeypatch):
    cluster_module = importlib.import_module('tests.postgres_cluster')
    directory = tmp_path / 'synthetic'
    directory.mkdir()
    sentinel = directory / 'sentinel'
    sentinel.touch()

    class RunningServer:
        def poll(self):
            return None

        def send_signal(self, _signal):
            pass

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired('synthetic postgres', timeout or 0)

    cluster = cluster_module.PostgresCluster(directory)
    monkeypatch.setattr(cluster, 'process', RunningServer())
    with pytest.raises(pytest.UsageError, match=str(directory)):
        cluster.close()
    assert sentinel.is_file()
