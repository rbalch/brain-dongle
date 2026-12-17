import os
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'release-tag.py'


def git(repo, *args, env=None):
    return subprocess.run(['git', *args], cwd=repo, env=env, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, 'init', '-q')
    git(tmp_path, 'config', 'user.name', 'Test')
    git(tmp_path, 'config', 'user.email', 'test@example.invalid')
    git(tmp_path, 'config', 'commit.gpgsign', 'false')
    git(tmp_path, 'config', 'tag.gpgsign', 'false')
    commit(tmp_path)
    return tmp_path


def commit(repo):
    env = os.environ | {
        'GIT_AUTHOR_DATE': '2026-12-08T23:00:00Z',
        'GIT_COMMITTER_DATE': '2026-12-09T01:00:00Z',
    }
    git(repo, 'commit', '--allow-empty', '-qm', 'fixture', env=env)


def preview(repo, *args, env=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_free_base_and_read_only(repo):
    before = (git(repo, 'show-ref', '--head'), git(repo, 'status', '--porcelain'))
    for args in ((), ('--rev', 'HEAD')):
        result = preview(repo, *args)
        assert (result.returncode, result.stdout, result.stderr) == (0, 'new v2026.12.9\n', '')
    assert before == (git(repo, 'show-ref', '--head'), git(repo, 'status', '--porcelain'))


def test_existing_numeric_and_other_date(repo):
    git(repo, 'tag', 'v2025.1.1.9')
    git(repo, 'tag', '-a', 'v2025.1.1.10', '-m', 'fixture')
    result = preview(repo)
    assert result.stdout == 'existing v2025.1.1.10\n'
    assert result.returncode == 0


def test_first_gap_and_ignore_invalid(repo):
    for tag in ('v2026.12.9', 'v2026.12.9.2', 'v2026.12.9.4', 'v1.2.3', 'v2026.02.9', 'v2026.2.30'):
        git(repo, 'tag', tag)
    old = git(repo, 'rev-parse', 'HEAD')
    commit(repo)
    assert preview(repo).stdout == 'new v2026.12.9.3\n'
    assert preview(repo, '--rev', old).stdout == 'existing v2026.12.9.4\n'


@pytest.mark.parametrize('args', [('--rev', 'missing'), ('--rev=-help',)])
def test_invalid_revision(repo, args):
    result = preview(repo, *args)
    assert result.returncode != 0 and result.stdout == ''
    assert result.stderr and 'Traceback' not in result.stderr


def test_non_repo(tmp_path):
    result = preview(tmp_path)
    assert result.returncode != 0 and result.stdout == ''
    assert result.stderr and 'Traceback' not in result.stderr


def test_missing_git(repo):
    result = preview(repo, env=os.environ | {'PATH': ''})
    assert result.returncode != 0 and result.stdout == ''
    assert result.stderr and 'Traceback' not in result.stderr


def test_ignores_malformed_tags_on_target(repo):
    for tag in (
        'v2026.02.9',
        'v2026.2.30',
        'v2026.12.09',
        'v2026.12.9.01',
        'v2026.12.9.1',
        'v1.2.3',
        'release-2026.12.9',
    ):
        git(repo, 'tag', tag)
    result = preview(repo)
    assert (result.returncode, result.stdout, result.stderr) == (0, 'new v2026.12.9\n', '')
