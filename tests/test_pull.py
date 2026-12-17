import json
import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain_dongle import __version__, cli, pull
from tests.conftest import CliEnv

FAKESSH = Path(__file__).parent / 'fixtures' / 'fakessh'

needs_user = pytest.mark.skipif(os.geteuid() == 0, reason='permission tests assume a non-root user')


def make_home(root: Path, claude: bool = True, codex: bool = True, pi: bool = False) -> Path:
    home = root / 'home'
    if claude:
        (home / '.claude' / 'projects' / 'p').mkdir(parents=True)
        (home / '.claude' / 'projects' / 'p' / 'a.jsonl').write_text('{"a": 1}\n')
    if codex:
        (home / '.codex' / 'sessions' / '2026' / '12' / '02').mkdir(parents=True)
        (home / '.codex' / 'sessions' / '2026' / '12' / '02' / 'r.jsonl').write_text('{"r": 1}\n')
    if pi:
        (home / '.pi' / 'agent' / 'sessions' / 'x').mkdir(parents=True)
        (home / '.pi' / 'agent' / 'sessions' / 'x' / 'b.jsonl').write_text('{"b": 1}\n')
    return home


def write_config(env: CliEnv, hosts: dict[str, str]) -> None:
    lines = [f'inbox = "{env.inbox}"', f'archive = "{env.archive}"']
    for name, target in hosts.items():
        lines += [f'[hosts.{name}]', f'pull = "{target}"']
    env.config.write_text('\n'.join(lines) + '\n')


def tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file()}


@pytest.fixture(autouse=True)
def restore_modes(tmp_path: Path) -> Iterator[None]:
    """A failing test must not leave unreadable directories behind for pytest's cleanup."""
    yield
    for p in [tmp_path, *tmp_path.rglob('*')]:
        if p.is_dir() and not p.is_symlink():
            p.chmod(0o755)


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    h = make_home(tmp_path)
    monkeypatch.setenv('HOME', str(h))
    return h


@pytest.fixture
def fakessh(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Put fakessh first on PATH as `ssh`; the fake remote home is `tmp_path/home`. Returns the call log."""
    bin_dir = tmp_path / 'bin'
    bin_dir.mkdir()
    shutil.copy(FAKESSH, bin_dir / 'ssh')
    log = tmp_path / 'fakessh.log'
    monkeypatch.setenv('PATH', f'{bin_dir}{os.pathsep}{os.environ["PATH"]}')
    monkeypatch.setenv('FAKESSH_LOG', str(log))
    monkeypatch.setenv('FAKESSH_HOME', str(tmp_path / 'home'))
    monkeypatch.setenv('HOME', str(tmp_path / 'nohome'))  # a stray local read must not find anything
    return log


def attempts(db: psycopg.Connection) -> list[tuple]:
    return db.execute('select host, status, error, finished_at from pull_attempts order by id').fetchall()


def beat(env: CliEnv, host: str) -> dict:
    return json.loads((env.inbox / host / '_ship.json').read_text())


def test_local_pull(cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 0
    assert capsys.readouterr().out.strip() == 'hostA: ok (claude 1, codex 1, pi absent, atuin absent)'
    inbox = cli_env.inbox / 'hostA'
    assert (inbox / 'claude' / 'p' / 'a.jsonl').read_bytes() == b'{"a": 1}\n'
    assert (inbox / 'codex' / '2026' / '12' / '02' / 'r.jsonl').read_bytes() == b'{"r": 1}\n'
    hb = beat(cli_env, 'hostA')
    assert hb['host'] == 'hostA'
    assert hb['shipper_version'] == __version__ == '0.0.0.dev0'
    assert hb['sources'] == {
        'claude': {'status': 'ok', 'files': 1},
        'codex': {'status': 'ok', 'files': 1},
        'pi': {'status': 'absent'},
        'atuin': {'status': 'absent'},
    }
    rows = attempts(db)
    assert len(rows) == 1
    assert rows[0][:3] == ('hostA', 'ok', None)
    assert rows[0][3] is not None
    assert [p.name for p in inbox.iterdir() if p.name.startswith('_ship')] == ['_ship.json']


def test_ssh_pull_with_port(cli_env: CliEnv, tmp_path: Path, fakessh: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make_home(tmp_path)
    write_config(cli_env, {'hostB': 'ssh://ryan@hostb:2222'})
    assert cli.main(['pull', 'hostB']) == 0
    assert capsys.readouterr().out.strip() == 'hostB: ok (claude 1, codex 1, pi absent, atuin absent)'
    assert (cli_env.inbox / 'hostB' / 'claude' / 'p' / 'a.jsonl').read_bytes() == b'{"a": 1}\n'
    assert (cli_env.inbox / 'hostB' / 'codex' / '2026' / '12' / '02' / 'r.jsonl').exists()
    assert beat(cli_env, 'hostB')['sources']['pi'] == {'status': 'absent'}
    calls = [line.split() for line in fakessh.read_text().splitlines()]
    assert len(calls) == 4
    for argv in calls:
        assert '-p' in argv
        assert argv[argv.index('-p') + 1] == '2222'
        assert 'BatchMode=yes' in argv
        assert 'ControlPath=none' in argv
        assert argv[argv.index('-l') + 1] == 'ryan'
        assert 'hostb' in argv
        assert '-i' not in argv
        assert '-F' not in argv


def test_ssh_alias_target(cli_env: CliEnv, tmp_path: Path, fakessh: Path) -> None:
    make_home(tmp_path)
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    assert cli.main(['pull', 'hostB']) == 0
    lines = fakessh.read_text().splitlines()
    assert lines
    for line in lines:
        argv = line.split()
        assert 'hostb' in argv
        assert '-l' not in argv
        assert '-p' not in argv


def test_unreachable(
    cli_env: CliEnv, db: psycopg.Connection, fakessh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostC': 'ssh://ryan@unreachable.invalid'})
    assert cli.main(['pull', 'hostC']) == 1
    err = capsys.readouterr().err
    assert err.startswith('hostC: unreachable: ssh: connect to host')
    assert len(fakessh.read_text().splitlines()) == 1
    assert not (cli_env.inbox / 'hostC' / '_ship.json').exists()
    rows = attempts(db)
    assert len(rows) == 1
    assert rows[0][1] == 'unreachable'
    assert rows[0][2].startswith('ssh: connect to host')
    assert rows[0][3] is not None


def test_all_continues_after_unreachable(
    cli_env: CliEnv, db: psycopg.Connection, tmp_path: Path, fakessh: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_home(tmp_path)
    write_config(cli_env, {'hostB': 'ssh://hostb', 'hostC': 'ssh://unreachable.invalid', 'hostN': 'ssh://hostn'})
    assert cli.main(['pull', '--all']) == 1
    assert (cli_env.inbox / 'hostB' / '_ship.json').exists()
    assert not (cli_env.inbox / 'hostC' / '_ship.json').exists()
    assert [r[:2] for r in attempts(db)] == [('hostB', 'ok'), ('hostC', 'unreachable'), ('hostN', 'ok')]
    out = capsys.readouterr()
    assert 'hostB: ok' in out.out
    assert 'hostC: unreachable' in out.err


def test_all_ignores_hosts_without_pull(cli_env: CliEnv, db: psycopg.Connection, home: Path) -> None:
    write_config(cli_env, {'hostA': 'local'})
    with cli_env.config.open('a') as f:
        f.write('[hosts.quiet]\nmax_silent_nights = 2\n')
    assert cli.main(['pull', '--all']) == 0
    assert [r[0] for r in attempts(db)] == ['hostA']


@needs_user
def test_unreadable_source_fails(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    locked = home / '.claude' / 'projects' / 'p' / 'locked'
    locked.mkdir()
    (locked / 'x.jsonl').write_text('x')
    locked.chmod(0)
    try:
        write_config(cli_env, {'hostA': 'local'})
        assert cli.main(['pull', 'hostA']) == 1
    finally:
        locked.chmod(0o755)
    err = capsys.readouterr().err
    assert err.startswith('hostA: failed: ')
    assert 'rsync exit 23' in err
    sources = beat(cli_env, 'hostA')['sources']
    assert sources['claude']['status'] == 'error'
    assert sources['claude']['error'].startswith('rsync exit 23: ')
    assert sources['codex'] == {'status': 'ok', 'files': 1}
    rows = attempts(db)
    assert rows[0][1] == 'failed'
    assert rows[0][2].startswith('rsync exit 23: ')


def test_force_twice_is_identical(cli_env: CliEnv, db: psycopg.Connection, home: Path) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA', '--force']) == 0
    first = {k: v for k, v in tree(cli_env.inbox).items() if not k.endswith('_ship.json')}
    assert cli.main(['pull', 'hostA', '--force']) == 0
    assert {k: v for k, v in tree(cli_env.inbox).items() if not k.endswith('_ship.json')} == first
    assert len(attempts(db)) == 2


def test_skip_within_twelve_hours(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 0
    capsys.readouterr()
    assert cli.main(['pull', 'hostA']) == 0
    out = capsys.readouterr().out.strip()
    assert out.startswith('hostA: skipped (ok at ')
    assert out.endswith(' UTC)')
    assert len(attempts(db)) == 1
    db.execute("update pull_attempts set started_at = now() - interval '13 hours'")
    assert cli.main(['pull', 'hostA']) == 0
    assert capsys.readouterr().out.strip().startswith('hostA: ok')
    assert len(attempts(db)) == 2


def test_failed_attempt_does_not_skip(cli_env: CliEnv, db: psycopg.Connection, home: Path) -> None:
    write_config(cli_env, {'hostA': 'local'})
    db.execute("insert into pull_attempts (host, started_at, status) values ('hostA', now(), 'failed')")
    assert cli.main(['pull', 'hostA']) == 0
    assert len(attempts(db)) == 2


def test_deleted_file_stays(cli_env: CliEnv, home: Path) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA', '--force']) == 0
    (home / '.claude' / 'projects' / 'p' / 'a.jsonl').unlink()
    assert cli.main(['pull', 'hostA', '--force']) == 0
    assert (cli_env.inbox / 'hostA' / 'claude' / 'p' / 'a.jsonl').read_bytes() == b'{"a": 1}\n'


def test_dry_run(
    cli_env: CliEnv,
    db: psycopg.Connection,
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    inbox = tmp_path / 'nope'
    cli_env.config.write_text(f'inbox = "{inbox}"\n[hosts.hostA]\npull = "ssh://ryan@hostb:2222"\n')
    monkeypatch.setenv('BDONGLE_DATABASE_URL', 'postgresql://127.0.0.1:1/never_test?connect_timeout=1')
    assert cli.main(['pull', '--all', '--dry-run']) == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 4
    assert all('rsync' in line for line in lines)
    assert all('--stats' in line for line in lines[:3])
    assert '--stats' not in lines[3]
    assert 'ryan@hostb:.claude/projects/' in lines[0]
    assert not inbox.exists()
    assert attempts(db) == []


def test_unknown_host(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    write_config(cli_env, {'hostA': 'local'})
    with cli_env.config.open('a') as f:
        f.write('[hosts.nopull]\nmax_silent_nights = 2\n')
    assert cli.main(['pull', 'nohost']) == 2
    assert capsys.readouterr().err.strip() == 'nohost: no pull target in config'
    assert cli.main(['pull', 'nopull']) == 2


def test_host_xor_all(cli_env: CliEnv) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(['pull'])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        cli.main(['pull', 'hostA', '--all'])
    assert exc.value.code == 2


def test_ingest_lands_pulled_inbox(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    assert cli.main(['pull', 'hostA']) == 0
    capsys.readouterr()
    assert cli.main(['ingest']) == 0
    assert 'landed 2 files' in capsys.readouterr().out
    assert db.execute("select count(*) from ships where host = 'hostA'").fetchone() == (1,)


def test_unexpected_exception_in_one_host_does_not_stop_the_next(
    cli_env: CliEnv,
    db: psycopg.Connection,
    tmp_path: Path,
    fakessh: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_home(tmp_path)
    write_config(cli_env, {'hostB': 'ssh://hostb', 'hostC': 'ssh://hostc'})
    real = pull.Puller.run_rsync

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        if 'hostb' in ' '.join(argv):
            raise RuntimeError('boom')
        return real(self, argv)

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    assert cli.main(['pull', '--all']) == 1
    rows = attempts(db)
    assert [r[:3] for r in rows] == [('hostB', 'failed', 'RuntimeError: boom'), ('hostC', 'ok', None)]
    assert all(r[3] is not None for r in rows)
    assert (cli_env.inbox / 'hostC' / '_ship.json').exists()
    out = capsys.readouterr()
    assert 'hostB: failed: RuntimeError: boom' in out.err
    assert 'hostC: ok' in out.out


def test_killed_pull_leaves_running(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    real = pull.Puller.run_rsync
    calls: list[int] = []

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real(self, argv)

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    with pytest.raises(KeyboardInterrupt):
        cli.main(['pull', 'hostA'])
    rows = attempts(db)
    assert len(rows) == 1
    assert rows[0][1] == 'running'
    assert rows[0][3] is None


@needs_user
def test_heartbeat_write_failure(
    cli_env: CliEnv,
    db: psycopg.Connection,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    real = pull.Puller.run_rsync
    calls: list[int] = []
    host_dir = cli_env.inbox / 'hostA'

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        done = real(self, argv)
        calls.append(1)
        if len(calls) == 3:
            host_dir.chmod(0o555)
        return done

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    try:
        assert cli.main(['pull', 'hostA']) == 1
        names = sorted(p.name for p in host_dir.iterdir())
    finally:
        host_dir.chmod(0o755)
    assert not any(n.startswith('_ship') for n in names)
    assert attempts(db)[0][1] == 'failed'
    assert capsys.readouterr().err.startswith('hostA: failed: ')


def fake_rsync(monkeypatch: pytest.MonkeyPatch, code: int, stderr: str) -> list[list[str]]:
    """Make the first rsync call fail with `code`/`stderr`; later calls report an absent source."""
    calls: list[list[str]] = []

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        calls.append(argv)
        if len(calls) == 1:
            return subprocess.CompletedProcess(argv, code, '', stderr)
        absent = 'rsync: [sender] change_dir "x" failed: No such file or directory (2)\n'
        return subprocess.CompletedProcess(argv, 23, '', absent)

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    return calls


def test_exit_12_with_ssh_line_is_unreachable(
    cli_env: CliEnv, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    stderr = 'ssh: connect to host hostb port 22: Connection refused\nrsync: connection unexpectedly closed (0 bytes)\n'
    calls = fake_rsync(monkeypatch, 12, stderr)
    assert cli.main(['pull', 'hostB']) == 1
    assert len(calls) == 1
    assert not (cli_env.inbox / 'hostB' / '_ship.json').exists()
    rows = attempts(db)
    assert [r[1] for r in rows] == ['unreachable']
    assert rows[0][2] == 'ssh: connect to host hostb port 22: Connection refused'
    assert capsys.readouterr().err.startswith('hostB: unreachable: ssh: connect to host')


def test_exit_12_without_ssh_line_is_a_source_error(
    cli_env: CliEnv, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    calls = fake_rsync(monkeypatch, 12, 'rsync: connection unexpectedly closed (0 bytes received so far) [Receiver]\n')
    assert cli.main(['pull', 'hostB']) == 1
    assert len(calls) == 4
    claude = beat(cli_env, 'hostB')['sources']['claude']
    assert claude['status'] == 'error'
    assert claude['error'].startswith('rsync exit 12: rsync: connection unexpectedly closed')
    assert attempts(db)[0][1] == 'failed'


def scripted_rsync(monkeypatch: pytest.MonkeyPatch, fail_at: int, stderr: str) -> list[list[str]]:
    """Every rsync call succeeds with normal stats, except call number `fail_at` (1-based), which exits 255."""
    calls: list[list[str]] = []

    def run_rsync(self: pull.Puller, argv: list[str]) -> subprocess.CompletedProcess:
        calls.append(argv)
        if len(calls) == fail_at:
            return subprocess.CompletedProcess(argv, 255, '', stderr)
        return subprocess.CompletedProcess(argv, 0, 'Number of files: 2 (reg: 1, dir: 1)\n', '')

    monkeypatch.setattr(pull.Puller, 'run_rsync', run_rsync)
    return calls


def test_exit_255_on_a_later_source_is_an_error(
    cli_env: CliEnv, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(cli_env, {'hostB': 'ssh://hostb'})
    calls = scripted_rsync(monkeypatch, 2, 'ssh: connect to host hostb port 22: Connection refused\n')
    assert cli.main(['pull', 'hostB']) == 1
    assert len(calls) == 4
    sources = beat(cli_env, 'hostB')['sources']
    assert sources['claude'] == {'status': 'ok', 'files': 1}
    assert sources['codex']['status'] == 'error'
    assert sources['codex']['error'].startswith('rsync exit 255: ssh: connect to host')
    assert sources['atuin'] == {'status': 'absent'}
    assert attempts(db)[0][1] == 'failed'


def test_local_exit_255_is_never_unreachable(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(cli_env, {'hostA': 'local'})
    calls = scripted_rsync(monkeypatch, 1, 'ssh: odd message\n')
    assert cli.main(['pull', 'hostA']) == 1
    assert len(calls) == 3
    assert beat(cli_env, 'hostA')['sources']['claude']['status'] == 'error'
    assert attempts(db)[0][1] == 'failed'


def test_all_skips_host_whose_pattern_matches(
    cli_env: CliEnv, db: psycopg.Connection, home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(cli_env, {'hostA': 'local', 'hostW': 'local'})
    with cli_env.config.open('a') as f:
        f.write('skip = ["* * * * *"]\n')  # appended to the last table: hostW, skipped at every minute
    assert cli.main(['pull', '--all']) == 0
    assert [r[0] for r in attempts(db)] == ['hostA']
    assert 'hostW: skipped (skip "* * * * *")' in capsys.readouterr().out
    assert cli.main(['pull', 'hostW']) == 0
    assert 'hostW: skipped (skip "* * * * *")' in capsys.readouterr().out
    assert [r[0] for r in attempts(db)] == ['hostA']
    assert cli.main(['pull', 'hostW', '--force']) == 0
    assert [r[0] for r in attempts(db)] == ['hostA', 'hostW']


def test_pattern_that_does_not_match_pulls(cli_env: CliEnv, db: psycopg.Connection, home: Path) -> None:
    write_config(cli_env, {'hostW': 'local'})
    with cli_env.config.open('a') as f:
        f.write('skip = ["* * 31 2 *"]\n')  # 31 February never comes
    assert cli.main(['pull', '--all']) == 0
    assert [r[0] for r in attempts(db)] == ['hostW']
