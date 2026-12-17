import subprocess
import sys


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, '-m', 'brain_dongle.cli', *args], check=False, capture_output=True, text=True
    )


def test_help_lists_db() -> None:
    result = run('--help')
    assert result.returncode == 0
    assert 'db' in result.stdout


def test_version() -> None:
    result = run('--version')
    assert result.returncode == 0
    assert result.stdout.strip() == 'bdongle 0.0.0.dev0'


def test_db_migrate_help() -> None:
    result = run('db', 'migrate', '--help')
    assert result.returncode == 0
