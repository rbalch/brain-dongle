"""Plan from verified workspace facts. No Herdr, agents or network."""

import subprocess

import pytest

from brain_dongle import console
from brain_dongle.console import remote

ROOT = '/demo/code/catalog'
CUSTOM = {'id': 'w7', 'label': 'Store', 'checkout': ROOT, 'tabs': ['Work', 'Orchestrator']}
PLANNER = {'agent': 'Claude', 'session': '0bd146c0-4d14-4872-8c11-5cc92a3db657', 'state': 'idle', 'mode': 'plan'}
RUNNING = CUSTOM | {'planner': PLANNER}


def plan(*spaces, project='catalog', paths=(ROOT,), client='Codex'):
    calls = []

    def lookup(name):
        calls.append(('lookup', name))
        return paths

    def default():
        calls.append('default')
        return client

    result = console.plan_start(project=project, workspaces=list(spaces), lookup=lookup, default_client=default)
    if result['status'] != 'ready':
        assert not result['add_tabs'] and result['launch'] is None and not result.get('session')
    return result, calls


def test_new_workspace_ignores_lookalike_label_and_reserves_tabs():
    result, calls = plan(CUSTOM | {'label': 'catalog', 'checkout': '/demo/docs'})
    assert calls == [('lookup', 'catalog'), 'default']
    assert result['checkout'] == ROOT
    assert result['add_tabs'] == ['Work', 'Planner', 'Seshat', 'Watch']
    assert result['launch'] == {'client': 'Codex', 'mode': 'plan', 'role': 'Planner'}


def test_custom_layout_needs_one_role():
    result, calls = plan(CUSTOM)
    assert calls == ['default']
    assert result['workspace'] == 'w7'
    assert result['add_tabs'] == ['Planner']


@pytest.mark.parametrize('pending', [[], ['Seshat', 'Watch'], ['Watch']])
def test_renamed_running_planner_and_remaining_tabs(pending):
    result, calls = plan(RUNNING | {'pending_tabs': pending})
    assert not calls and result['session'] == PLANNER['session']
    assert result['workspace'] == 'w7' and result['client'] == 'Claude'
    assert result['launch'] is None and result['add_tabs'] == pending


@pytest.mark.parametrize('state', ['working', 'waiting', 'blocked', 'unknown'])
def test_busy_planner_is_never_replaced(state):
    result, calls = plan(RUNNING | {'planner': PLANNER | {'state': state}})
    assert result['status'] == 'busy' and not calls


@pytest.mark.parametrize(
    'planner',
    [None, {}, PLANNER | {'session': '/tmp/session'}, PLANNER | {'mode': 'write'}, PLANNER | {'agent': 'unknown'}],
)
def test_unverified_planner_blocks_substitution(planner):
    result, calls = plan(CUSTOM | {'planner': planner})
    assert result['status'] == 'unknown' and not calls


@pytest.mark.parametrize(
    'extra',
    [
        {'status': 'stale'},
        {'id': None},
        {'checkout': '/demo/../catalog'},
        {'pending_tabs': ['Work']},
        {'pending_tabs': ['Watch', 'Watch']},
        {'pending_tabs': ['Planner']},
    ],
)
def test_incomplete_or_invalid_snapshot_blocks_lookup(extra):
    result, calls = plan(RUNNING | extra)
    assert result['status'] == 'unknown' and not calls


def test_conflicting_worktrees_need_path_choice_before_defaults():
    result, calls = plan(CUSTOM, CUSTOM | {'id': 'w8', 'checkout': '/demo/other/catalog'})
    assert result['status'] == 'choose' and not calls
    assert result['paths'] == [ROOT, '/demo/other/catalog']


@pytest.mark.parametrize('paths', [('/demo/code/Catalog',), (ROOT, '/demo/code/catalog-old')])
def test_folder_matches_need_exact_unique_path(paths):
    result, calls = plan(paths=paths)
    assert result['status'] == 'choose' and result['paths'] == list(paths)
    assert calls == [('lookup', 'catalog')]


def test_missing_project_or_client():
    result, calls = plan(paths=[])
    assert result['status'] == 'missing' and calls == [('lookup', 'catalog')]
    result, calls = plan(client=None)
    assert result['status'] == 'configure' and calls[-1] == 'default'


@pytest.mark.parametrize('project', ['..', '../foo', '/catalog', 'x;pwd', '-C', '$(pwd)', 'x\n', 'a/b'])
def test_invalid_name_never_reaches_lookup(project):
    result, calls = plan(project=project)
    assert result['status'] == 'invalid' and not calls


def test_failing_read_cannot_start_a_workspace():
    def offline(*args):
        raise TimeoutError

    result = console.plan_start(
        project='catalog', workspaces=[], lookup=offline, default_client=lambda: pytest.fail('unexpected default')
    )
    assert result['status'] == 'unknown' and not result['add_tabs'] and not result['launch']


def test_lookup_checks_only_direct_git_roots(tmp_path, monkeypatch):
    from brain_dongle.console.planning import find_checkouts

    repo = tmp_path / 'catalog'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    (repo / 'catalog-fork').mkdir()
    (tmp_path / 'catalog-copy').mkdir()
    (tmp_path / 'catalog.md').write_text('not a repository')
    monkeypatch.setenv('GIT_DIR', str(tmp_path / 'missing'))
    assert find_checkouts('catalog', folder=tmp_path) == [str(repo)]
    assert find_checkouts('missing', folder=tmp_path) == []
    with pytest.raises(ValueError):
        find_checkouts('../catalog', folder=tmp_path)


@pytest.mark.parametrize('part', ['root', 'child', 'git'])
def test_lookup_rejects_symlink_escapes_before_git(tmp_path, part, monkeypatch):
    from brain_dongle.console.planning import find_checkouts

    folder = tmp_path / 'code'
    outside = tmp_path / 'other'
    outside.mkdir()
    escape = {'root': folder, 'child': folder / 'catalog', 'git': folder / 'catalog' / '.git'}[part]
    escape.parent.mkdir(parents=True, exist_ok=True)
    escape.symlink_to(outside)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: pytest.fail('unexpected git'))
    with pytest.raises(ValueError):
        find_checkouts('catalog', folder=folder)


def test_reused_workspace_id_cannot_select_a_planner():
    result, calls = plan(RUNNING, CUSTOM | {'checkout': '/demo/docs'})
    assert result['status'] == 'unknown' and not calls


def test_lookup_rechecks_directory_identity_after_git(tmp_path, monkeypatch):
    from brain_dongle.console.planning import find_checkouts

    repo = tmp_path / 'catalog'
    (repo / '.git').mkdir(parents=True)

    def replace(*args, **kwargs):
        repo.rename(tmp_path / 'moved')
        (repo / '.git').mkdir(parents=True)
        return str(repo)

    monkeypatch.setattr(remote, 'run', replace)
    with pytest.raises(ValueError):
        find_checkouts('catalog', folder=tmp_path)
