"""Acceptance tests for release builds and publication."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]


def workflow(name):
    return yaml.safe_load((ROOT / '.github/workflows' / name).read_text())


def test_ci_runs_make_check_only_on_pull_requests():
    ci = workflow('ci.yml')
    assert ci[True] == {'pull_request': None}
    assert 'nix' not in ci['jobs']
    steps = ci['jobs']['gate']['steps']
    assert sum(step.get('run', '').startswith('make check') for step in steps) == 1


def test_workflow_builds_before_publication():
    release = workflow('release.yml')
    assert set(release[True]) == {'pull_request', 'push'}
    assert release[True]['pull_request']['branches'] == ['main']
    assert release[True]['push']['branches'] == ['main']
    assert release['permissions']['contents'] == 'read'
    jobs = release['jobs']
    build = jobs['build']
    assert set(build['strategy']['matrix']['os']) == {'ubuntu-latest', 'ubuntu-24.04-arm'}
    commands = '\n'.join(step.get('run', '') for step in build['steps'])
    assert 'nix build' in commands and 'nix flake check' in commands
    assert './result/bin/bdongle --version' in commands
    publish = jobs['publish']
    assert publish['needs'] == ['build']
    assert publish['permissions']['contents'] == 'write'
    assert 'push' in publish['if'] and 'refs/heads/main' in publish['if']
    checkout = next(s for s in publish['steps'] if s.get('uses', '').startswith('actions/checkout'))
    assert checkout['with']['fetch-depth'] == 0
    assert checkout['with']['persist-credentials'] is False
    assert 'cancel-in-progress' in release['concurrency']


def git(repo, *args, env=None):
    clean_env = {
        'PATH': os.environ['PATH'],
        'HOME': str(repo.parent),
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
    }
    if env is not None:
        clean_env.update({k: env[k] for k in ('GIT_AUTHOR_DATE', 'GIT_COMMITTER_DATE') if k in env})
    return subprocess.run(
        ['git', *args], cwd=repo, env=clean_env, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture
def publication(tmp_path):
    repo = tmp_path / 'repo'
    repo.mkdir()
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'test@example.invalid')
    git(repo, 'config', 'user.name', 'Test')
    (repo / 'file').write_text('synthetic')
    git(repo, 'add', 'file')
    env = {
        'PATH': os.environ['PATH'],
        'HOME': str(tmp_path),
        'GIT_CONFIG_NOSYSTEM': '1',
        'GIT_CONFIG_GLOBAL': '/dev/null',
        'GIT_AUTHOR_DATE': '2026-12-09T12:00:00Z',
        'GIT_COMMITTER_DATE': '2026-12-09T12:00:00Z',
    }
    git(repo, 'commit', '-qm', 'fixture', env=env)
    sha = git(repo, 'rev-parse', 'HEAD')
    scripts = repo / 'scripts'
    scripts.mkdir()
    shutil.copy(ROOT / 'scripts/release-tag.py', scripts)
    if (ROOT / 'scripts/publish-release.py').exists():
        shutil.copy(ROOT / 'scripts/publish-release.py', scripts)
    bindir = tmp_path / 'bin'
    bindir.mkdir()
    log = tmp_path / 'calls'
    gh = bindir / 'gh'
    gh.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$*" >> "$CALLS"\ncase "$1 $2" in\n  "api --paginate") printf "%s" "$VIEW"; printf "%s" "$VIEW_ERROR" >&2; exit "$VIEW_EXIT";;\n  "release create") exit "$CREATE_EXIT";;\nesac\nexit 1\n'
    )
    gh.chmod(0o755)
    env.update(
        PATH=f'{bindir}:{env["PATH"]}',
        CALLS=str(log),
        VIEW='[[]]',
        VIEW_ERROR='',
        VIEW_EXIT='0',
        GITHUB_REPOSITORY='example/repo',
        CREATE_EXIT='0',
        GITHUB_EVENT_NAME='push',
        GITHUB_REF='refs/heads/main',
        GITHUB_SHA=sha,
    )

    def run(**overrides):
        return subprocess.run(
            [sys.executable, str(repo / 'scripts/publish-release.py')],
            cwd=repo,
            env=env | overrides,
            capture_output=True,
            text=True,
            check=False,
        )

    return repo, sha, log, run


def test_new_release(publication):
    repo, sha, log, run = publication
    result = run()
    assert result.returncode == 0, result.stderr
    assert f'release create v2026.12.9 --target {sha} --title v2026.12.9 --generate-notes' in log.read_text()
    assert git(repo, 'tag', '--list') == ''


@pytest.mark.parametrize(
    'change',
    [
        {'GITHUB_EVENT_NAME': 'pull_request'},
        {'GITHUB_REF': 'refs/heads/develop'},
        {'GITHUB_SHA': '0' * 40},
    ],
)
def test_rejects_wrong_context(publication, change):
    _, _, log, run = publication
    assert run(**change).returncode != 0
    assert not log.exists()


def test_second_tag(publication):
    repo, sha, log, run = publication
    git(repo, 'tag', 'v2026.12.9', 'HEAD')
    (repo / 'file').write_text('another synthetic commit')
    git(repo, 'add', 'file')
    env = os.environ | {'GIT_AUTHOR_DATE': '2026-12-09T13:00:00Z', 'GIT_COMMITTER_DATE': '2026-12-09T13:00:00Z'}
    git(repo, 'commit', '-qm', 'second', env=env)
    sha = git(repo, 'rev-parse', 'HEAD')
    assert run(GITHUB_SHA=sha).returncode == 0
    assert 'release create v2026.12.9.2' in log.read_text()


def test_failed_create_is_failure(publication):
    _, _, _, run = publication
    assert run(CREATE_EXIT='1').returncode != 0


def test_existing_release_skips_write(publication):
    repo, sha, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    result = run(VIEW=f'[[{{"draft":false,"tag_name":"v2026.12.9","target_commitish":"{sha}"}}]]', VIEW_EXIT='0')
    assert result.returncode == 0, result.stderr
    assert 'release create' not in log.read_text()


def test_draft_is_rejected(publication):
    repo, sha, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    result = run(VIEW=f'[[{{"draft":true,"tag_name":"v2026.12.9","target_commitish":"{sha}"}}]]', VIEW_EXIT='0')
    assert result.returncode != 0
    assert 'release create' not in log.read_text()


@pytest.mark.parametrize('error', ['HTTP 401: Unauthorized', 'network error'])
def test_lookup_errors_fail_closed(publication, error):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    assert run(VIEW_ERROR=error, VIEW_EXIT='1').returncode != 0
    assert 'release create' not in log.read_text()


def test_missing_release_recovers_existing_tag(publication):
    repo, sha, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    result = run()
    assert result.returncode == 0, result.stderr
    assert (
        f'release create v2026.12.9 --target {sha} --title v2026.12.9 --generate-notes --verify-tag' in log.read_text()
    )


def test_malformed_helper_output_is_rejected(publication):
    repo, _, log, run = publication
    (repo / 'scripts/release-tag.py').write_text("print('new v2026.12.9 extra')\n")
    assert run().returncode != 0
    assert not log.exists()


def test_mismatched_tag_target_is_rejected(publication):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    (repo / 'scripts/release-tag.py').write_text("print('existing v2026.12.8')\n")
    assert run().returncode != 0
    assert not log.exists()


def test_workflow_guards():
    release = workflow('release.yml')
    assert release['concurrency']['group'] == '${{ github.workflow }}-${{ github.ref }}'
    assert release['concurrency']['cancel-in-progress'] == "${{ github.event_name == 'pull_request' }}"
    build = release['jobs']['build']
    assert build['runs-on'] == '${{ matrix.os }}'
    assert not build.get('continue-on-error', False)
    assert not release['jobs']['publish'].get('continue-on-error', False)
    assert 'always()' not in release['jobs']['publish']['if']


def test_exact_new_calls(publication):
    _, sha, log, run = publication
    assert run().returncode == 0
    assert log.read_text().splitlines() == [
        'api --paginate --slurp repos/example/repo/releases',
        f'release create v2026.12.9 --target {sha} --title v2026.12.9 --generate-notes',
    ]


def test_existing_tag_from_different_day(publication):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.8')
    result = run(VIEW='[[{"tag_name":"v2026.12.8","draft":false}]]')
    assert result.returncode == 0, result.stderr
    assert log.read_text().splitlines() == ['api --paginate --slurp repos/example/repo/releases']


@pytest.mark.parametrize('output', ['[]', '[[{}]]', 'not json'])
def test_ambiguous_api_output_fails(publication, output):
    _, _, log, run = publication
    assert run(VIEW=output).returncode != 0
    assert 'release create' not in log.read_text()


@pytest.mark.parametrize('output', [' new v2026.12.9', 'new v2026.12.9 ', 'new v2026.12.9\\nnew v2026.12.9'])
def test_helper_whitespace_is_rejected(publication, output):
    repo, _, log, run = publication
    (repo / 'scripts/release-tag.py').write_text(f'print({output!r})\n')
    assert run().returncode != 0
    assert not log.exists()


def test_conflicting_explicit_release_sha_is_rejected(publication):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    result = run(VIEW='[[{"tag_name":"v2026.12.9","draft":false,"target_commitish":"' + 'a' * 40 + '"}]]')
    assert result.returncode != 0
    assert 'release create' not in log.read_text()


def test_wrong_peeled_target_fails_before_lookup(publication):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    (repo / 'file').write_text('second synthetic commit')
    git(repo, 'add', 'file')
    env = os.environ | {'GIT_AUTHOR_DATE': '2026-12-09T13:00:00Z', 'GIT_COMMITTER_DATE': '2026-12-09T13:00:00Z'}
    git(repo, 'commit', '-qm', 'second', env=env)
    sha = git(repo, 'rev-parse', 'HEAD')
    (repo / 'scripts/release-tag.py').write_text("print('existing v2026.12.9')\n")
    assert run(GITHUB_SHA=sha).returncode != 0
    assert not log.exists()


def test_exact_recovery_calls(publication):
    repo, sha, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    assert run().returncode == 0
    assert log.read_text().splitlines() == [
        'api --paginate --slurp repos/example/repo/releases',
        f'release create v2026.12.9 --target {sha} --title v2026.12.9 --generate-notes --verify-tag',
    ]


def test_exact_second_tag_calls(publication):
    repo, _, log, run = publication
    git(repo, 'tag', 'v2026.12.9')
    (repo / 'file').write_text('second synthetic commit')
    git(repo, 'add', 'file')
    env = os.environ | {'GIT_AUTHOR_DATE': '2026-12-09T13:00:00Z', 'GIT_COMMITTER_DATE': '2026-12-09T13:00:00Z'}
    git(repo, 'commit', '-qm', 'second', env=env)
    sha = git(repo, 'rev-parse', 'HEAD')
    assert run(GITHUB_SHA=sha).returncode == 0
    assert log.read_text().splitlines() == [
        'api --paginate --slurp repos/example/repo/releases',
        f'release create v2026.12.9.2 --target {sha} --title v2026.12.9.2 --generate-notes',
    ]


def test_exact_workflow_guards():
    release = workflow('release.yml')
    build = release['jobs']['build']
    assert all(not step.get('continue-on-error', False) for step in build['steps'])
    publish = release['jobs']['publish']
    assert publish['if'] == "github.event_name == 'push' && github.ref == 'refs/heads/main'"
    assert 'env' not in publish
    assert all('GH_TOKEN' not in step.get('env', {}) for step in publish['steps'][:-1])
    assert publish['steps'][-1]['env']['GH_TOKEN'] == '${{ github.token }}'
