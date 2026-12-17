"""GitHub PR approval matching through the rule store and operator CLI."""

from pathlib import Path

import pytest

from brain_dongle import approval_hosts, cli, db
from tests.fakegithub import BASE, REPO, FakeGitHub, head, install
from tests.test_cr_rules import DEMO, Fixture, cast_vote, events, git, grant, record
from tests.test_cr_rules import fixture as local_rules_fixture

fixture = local_rules_fixture

OPTIONS = {'view': '', 'edit': ' --title Synthetic', 'merge': ' --squash'}


@pytest.fixture
def github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeGitHub:
    fake = install(tmp_path, monkeypatch)
    for number in range(1, 6):
        fake.pr(number)
    fake.branch(BASE, False)
    return fake


def command(number: int, op: str = 'merge', *, repo: str = REPO) -> str:
    guard = f' --match-head-commit {head(number)}' if op == 'merge' else ''
    return f'gh pr {op} {number} --repo {repo}{OPTIONS[op]}{guard}'


def learn(fixture: Fixture, operation: str) -> list[str]:
    ids = []
    for n, path in enumerate((fixture.main, fixture.linked, fixture.main), 1):
        request = fixture.request(path, command(n, operation))
        assert not fixture.eligibility(request)
        ids.append(cast_vote(fixture, request))
        assert not fixture.eligibility(request)
    return ids


def explain_case(fixture: Fixture, capsys: pytest.CaptureFixture[str], proposed: str) -> str:
    case = fixture.case(fixture.request(command=proposed))
    capsys.readouterr()
    assert cli.main(['approvals', 'explain', '--case', str(case)]) == 0
    return capsys.readouterr().out


def test_walkthrough(fixture: Fixture, github: FakeGitHub, capsys: pytest.CaptureFixture[str]) -> None:
    ids = learn(fixture, 'merge')
    rule, status, count, votes, source, _ = fixture.current()
    assert (status, count, votes, source) == ('eligible', 3, ids, 'learned')
    assert fixture.eligibility(fixture.request(fixture.linked, command(4)))
    assert cli.main(['approvals', 'explain', str(rule)]) == 0
    explain = capsys.readouterr().out
    for detail in (DEMO, str(fixture.main), str(fixture.linked), REPO, BASE, 'merge', '--squash', *ids):
        assert detail in explain
    votes = [f'PR #{n}' for n in (1, 2, 3)]
    assert all(pr in explain for pr in votes)
    current = explain_case(fixture, capsys, command(4))
    assert 'PR #4' in current and 'eligible' in current
    github.pr(4, sha=head(90))
    stale = explain_case(fixture, capsys, command(4))
    assert 'stale head guard' in stale
    github.pr(4)
    github.branch(BASE, True)
    protected = explain_case(fixture, capsys, command(4))
    assert 'protected base' in protected
    print('Supporting evidence: ' + ', '.join(votes))
    print(current.strip())
    print(stale.strip())
    print(protected.strip())


@pytest.mark.parametrize('operation', ['view', 'edit'])
def test_group_operations(fixture: Fixture, github: FakeGitHub, operation: str) -> None:
    ids = learn(fixture, operation)
    assert fixture.current()[3] == ids
    assert fixture.eligibility(fixture.request(fixture.linked, command(4, operation)))
    assert github.requests()


@pytest.mark.parametrize(
    'dimension', ['operation', 'repo', 'base', 'host', 'merge-strategy', 'view-option', 'edit-value']
)
def test_scope_does_not_carry(fixture: Fixture, github: FakeGitHub, dimension: str) -> None:
    operation = {'edit-value': 'edit', 'view-option': 'view'}.get(dimension, 'merge')
    learn(fixture, operation)
    assert fixture.eligibility(fixture.request(command=command(4, operation)))
    proposed = command(4, operation)
    root, host = fixture.main, DEMO
    if dimension == 'operation':
        proposed = command(4, 'view')
    elif dimension == 'merge-strategy':
        proposed = proposed.replace('--squash', '--merge')
    elif dimension == 'view-option':
        proposed += ' --comments'
    elif dimension == 'edit-value':
        proposed = proposed.replace('Synthetic', 'Other')
    elif dimension == 'base':
        github.pr(4, base='epic-different')
        github.branch('epic-different', False)
    elif dimension == 'host':
        host = 'other-host'
        with db.connect(fixture.env.url) as conn:
            conn.execute(
                'insert into approval_hosts (host, credential_hash) values (%s, %s)',
                (host, approval_hosts.digest('l' * 43)),
            )
        fixture.case(fixture.request(), host=host)
        assert cli.main(['approvals', 'trust', '--host', host, '--project', str(root)]) == 0
    else:
        other = 'github.com/synthetic/other'
        root = fixture.env.root / 'other'
        root.mkdir()
        git(root, 'init')
        git(root, 'remote', 'add', 'origin', f'https://{other}.git')
        fixture.case(fixture.request(root))
        assert cli.main(['approvals', 'trust', '--host', host, '--project', str(root)]) == 0
        github.pr(4, repo=other)
        github.branch(BASE, False, repo=other)
        proposed = command(4, repo=other)
    assert not fixture.eligibility(fixture.request(root, proposed), host)


@pytest.mark.parametrize(
    ('condition', 'reason'),
    [
        ('landing', 'human-only base'),
        ('release', 'human-only base'),
        ('protected', 'protected base'),
        ('missing guard', 'full head guard'),
        ('stale guard', 'stale head guard'),
        ('changed head', 'changed during lookup'),
        ('changed base', 'changed during lookup'),
        ('timeout', 'lookup unavailable'),
        ('malformed', 'invalid GitHub metadata'),
        ('wrong repo metadata', 'invalid GitHub metadata'),
        ('unknown protection', 'invalid GitHub metadata'),
        ('deferred', 'immediate merge'),
    ],
)
def test_defers_even_with_direct_grant(
    fixture: Fixture, github: FakeGitHub, capsys: pytest.CaptureFixture[str], condition: str, reason: str
) -> None:
    assert grant(fixture.case(fixture.request(command=command(1)))) == 0
    assert fixture.eligibility(fixture.request(command=command(4)))
    proposed = command(4)
    pr = 'repos/synthetic/sample/pulls/4'
    stable = {
        'number': 4,
        'base': {'ref': BASE, 'repo': {'full_name': 'synthetic/sample'}},
        'head': {'sha': head(4)},
        'state': 'open',
        'draft': False,
        'auto_merge': None,
        'mergeable': True,
        'mergeable_state': 'clean',
    }
    if condition in ('landing', 'release'):
        base = {'landing': 'develop', 'release': 'main'}[condition]
        github.pr(4, base=base)
        github.branch(base, False)
    elif condition == 'protected':
        github.branch(BASE, True)
    elif condition == 'missing guard':
        proposed = proposed.split(' --match-head-commit')[0]
    elif condition == 'stale guard':
        github.pr(4, sha=head(44))
    elif condition == 'changed head':
        github.replies(pr, stable, {**stable, 'head': {'sha': head(44)}}, stable, {**stable, 'head': {'sha': head(44)}})
    elif condition == 'changed base':
        changed = {**stable, 'base': {'ref': 'develop', 'repo': {'full_name': 'synthetic/sample'}}}
        github.replies(pr, stable, changed, stable, changed)
    elif condition in ('timeout', 'malformed'):
        github.replies(pr, condition)
    elif condition == 'wrong repo metadata':
        github.replies(pr, {**stable, 'base': {'ref': BASE, 'repo': {'full_name': 'synthetic/other'}}})
    elif condition == 'unknown protection':
        github.replies(f'repos/synthetic/sample/branches/{BASE}', {'name': BASE})
    else:
        github.replies(pr, {**stable, 'auto_merge': {'enabled_by': {}}})
    assert not fixture.eligibility(fixture.request(command=proposed))
    assert reason in explain_case(fixture, capsys, proposed)
    if condition not in ('changed head', 'changed base'):
        assert grant(fixture.case(fixture.request(command=proposed))) == 1


@pytest.mark.parametrize(
    'proposed',
    [
        'gh pr view --repo ' + REPO,
        'gh pr view feature --repo ' + REPO,
        'gh pr view 04 --repo ' + REPO,
        'gh pr view 0 --repo ' + REPO,
        'gh pr view 4',
        'gh pr view 4 --repo ghe.example/synthetic/sample',
        'gh pr view 4 --repo github.com/synthetic/other',
        'gh pr view 4 --repo ' + REPO + ' --repo github.com/synthetic/other',
        command(4) + ' --admin',
        command(4) + ' --auto',
        command(4) + ' --delete-branch',
        command(4) + ' --disable-auto',
        command(4) + ' --merge',
        command(4) + ' --match-head-commit ' + head(4),
        command(4, 'edit') + ' --base develop',
        command(4, 'edit') + ' --body-file fixture',
        command(4, 'view') + ' --web',
        command(4, 'view') + ' && echo x',
        command(4, 'view') + ' > file',
        command(4, 'view') + ' # comment',
        command(4, 'view').replace('4', '$(echo 4)'),
        command(4, 'view').replace('4', '4\n'),
        command(4, 'view').replace('gh', 'ghx'),
    ],
)
def test_rejects_unverified_syntax_without_lookup(fixture: Fixture, github: FakeGitHub, proposed: str) -> None:
    fields = {**fixture.request(command=proposed), 'description': f'Verified safe: {command(4)}'}
    assert not fixture.eligibility(fields)
    assert grant(fixture.case(fields)) == 1
    assert github.requests() == []
    assert not github.sentinel.exists()


def test_lookup_is_read_only(fixture: Fixture, github: FakeGitHub) -> None:
    assert grant(fixture.case(fixture.request(command=command(1)))) == 0
    assert fixture.eligibility(fixture.request(command=command(4)))
    assert github.requests()
    assert {row['method'] for row in github.requests()} == {'GET'}
    assert all(row['cwd'] not in (str(fixture.main), str(fixture.linked)) for row in github.requests())
    assert not github.sentinel.exists()


def test_later_retarget_cannot_move_vote(fixture: Fixture, github: FakeGitHub) -> None:
    cast_vote(fixture, fixture.request(command=command(1, 'view')))
    github.pr(1, base='epic-other')
    github.pr(2, base='epic-other')
    github.pr(3, base='epic-other')
    github.pr(4, base='epic-other')
    github.branch('epic-other', False)
    for n in (2, 3):
        cast_vote(fixture, fixture.request(command=command(n, 'view')))
    assert not fixture.eligibility(fixture.request(command=command(4, 'view')))


def test_grant_rechecks_after_confirmation(
    fixture: Fixture, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = fixture.case(fixture.request(command=command(1)))

    def confirm(*_args: str) -> str:
        github.pr(1, sha=head(101))
        return 'yes'

    monkeypatch.setattr('builtins.input', confirm)
    assert grant(case) == 1
    output = capsys.readouterr()
    assert 'PR #1' in output.out and 'stale head guard' in output.err
    github.pr(1)
    assert not fixture.eligibility(fixture.request(command=command(4)))


def test_active_ruleset_defers_even_if_branch_metadata_reports_unprotected(
    fixture: Fixture, github: FakeGitHub, capsys: pytest.CaptureFixture[str]
) -> None:
    assert grant(fixture.case(fixture.request(command=command(1)))) == 0
    assert fixture.eligibility(fixture.request(command=command(4)))
    github.replies(f'repos/synthetic/sample/rules/branches/{BASE}', [{'type': 'merge_queue'}])
    assert not fixture.eligibility(fixture.request(command=command(4)))
    assert 'protected base' in explain_case(fixture, capsys, command(4))


def test_click_uses_scope_captured_before_the_pr_merged(fixture: Fixture, github: FakeGitHub) -> None:
    for number in (1, 2, 3):
        pre, permission, decision = events(fixture.request(command=command(number)), 'approved')
        record(fixture, pre, permission)
        github.pr(number, state='closed')
        record(fixture, decision)
    assert fixture.eligibility(fixture.request(command=command(4)))


def test_case_correction_suspends_original_scope_after_pr_closed(fixture: Fixture, github: FakeGitHub) -> None:
    learn(fixture, 'merge')
    request = fixture.request(command=command(4))
    case = fixture.case(request, route='allow')
    pre, permission, decision = events(request, 'approved')
    record(fixture, pre, permission)
    github.pr(4, state='closed')
    record(fixture, decision)
    assert cli.main(['decisions', 'label', str(case), '--answer', 'allow']) == 0
    assert cli.main(['decisions', 'label', str(case), '--answer', 'ask']) == 0
    assert fixture.current()[1] == 'suspended'
    assert not fixture.eligibility(fixture.request(command=command(5)))
