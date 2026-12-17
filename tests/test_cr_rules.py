"""Acceptance tests for eligibility, operator changes and their evidence."""

import importlib
import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from brain_dongle import approval_hosts, cli, clicks, db, server
from brain_dongle.config import Config
from tests.conftest import CliEnv
from tests.test_cr_observations import TOKEN

DEMO = 'demo'
REMOTE = 'https://github.com/synthetic/sample.git'
CREDENTIAL = 'd' * 43


def git(cwd: Path, *args: str) -> None:
    subprocess.run(
        ['git', '-c', 'user.name=Synthetic', '-c', 'user.email=demo@example.test', '-C', str(cwd), *args],
        check=True,
        capture_output=True,
        timeout=10,
    )


@dataclass
class Fixture:
    env: CliEnv
    main: Path
    linked: Path

    def request(
        self, path: Path | None = None, command: str = 'make check', permission_class: str = 'local-bash'
    ) -> dict[str, str]:
        cwd = str(path or self.main)
        project = approval_hosts.discover_project(cwd)
        assert project is not None
        return {
            **project.fields(),
            'cwd': cwd,
            'tool': 'Bash',
            'time': datetime.now(UTC).isoformat(),
            'permission_class': permission_class,
            'session_id': 'synthetic-session',
            'turn_id': str(uuid4()),
            'command': command,
        }

    def case(self, fields: dict[str, str], *, route: str = 'abstain', host: str = DEMO) -> int:
        source_id = str(uuid4())
        with db.connect(self.env.url) as conn, conn.transaction():
            event = conn.execute(
                'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
                "values (%s, 'approval', %s, %s, %s) returning id",
                (host, source_id, Jsonb({**fields, 'project_trusted': True, 'transport': 'loopback'}), source_id),
            ).fetchone()
            assert event is not None
            row = conn.execute(
                "insert into decision_cases (event_id, kind, evidence) values (%s, 'approval', %s) returning id",
                (event[0], Jsonb(fields)),
            ).fetchone()
            assert row is not None
            conn.execute(
                'insert into decision_predictions (case_id, model, questions, probabilities, route) '
                "values (%s, 'synthetic', '{}', '{\"delegate\": {\"noul\": 0.99}}', %s)",
                (row[0], route),
            )
            return row[0]

    def eligibility(self, fields: dict[str, str], host: str = DEMO) -> bool:
        approval_rules = importlib.import_module('brain_dongle.approval_rules')
        with db.connect(self.env.url) as conn:
            return approval_rules.eligible(conn, host, fields) is not None

    def current(self) -> tuple:
        with db.connect(self.env.url) as conn:
            row = conn.execute(
                'select id, status, vote_count, vote_ids, grant_source, generation from approval_rules'
            ).fetchone()
            assert row is not None
            return row

    def votes(self, *outcomes: str) -> list[str]:
        return [
            cast_vote(self, self.request(self.main if i % 2 == 0 else self.linked), answer)
            for i, answer in enumerate(outcomes)
        ]


@pytest.fixture
def fixture(cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch) -> Fixture:
    monkeypatch.setattr('builtins.input', lambda *_: 'yes')
    main = cli_env.root / 'original'
    main.mkdir()
    git(main, 'init', '-b', 'original')
    (main / 'Makefile').write_text('check:\n\t@true\n')
    (main / 'test').mkdir()
    (main / 'test' / 'fixture').touch()
    git(main, 'add', '.')
    git(main, 'commit', '-m', 'Synthetic initial commit')
    git(main, 'remote', 'add', 'origin', REMOTE)
    linked = cli_env.root / 'linked'
    git(main, 'worktree', 'add', '-b', 'linked', str(linked))
    target = Fixture(cli_env, main, linked)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'insert into approval_hosts (host, credential_hash) values (%s, %s)',
            (DEMO, approval_hosts.digest(CREDENTIAL)),
        )
    target.case(target.request())
    assert cli.main(['approvals', 'trust', '--host', DEMO, '--project', str(main)]) == 0
    return target


def events(fields: dict[str, str], outcome: str, source: str = 'user') -> tuple[dict, dict, dict]:
    scope = {key: val for key, val in fields.items() if key != 'tool'}
    call_id = 'call_' + uuid4().hex
    evidence = []
    for kind in ('pre_tool_use', 'permission_request', 'tool_decision'):
        item: dict = {
            **scope,
            'event_id': str(uuid4()),
            'kind': kind,
            'version': clicks.VERSION,
            'time': datetime.now(UTC).isoformat(),
        }
        if kind != 'permission_request':
            item['call_id'] = call_id
        if kind == 'tool_decision':
            item.update(source=source, decision=outcome, single_use=True)
        evidence.append(item)
    return evidence[0], evidence[1], evidence[2]


def record(fixture: Fixture, *evidence: dict, proven: bool = True) -> None:
    with db.connect(fixture.env.url) as conn:
        for item in evidence:
            clicks.record(conn, DEMO, item, source_proven=proven)


def cast_vote(fixture: Fixture, fields: dict[str, str], outcome: str = 'approved', source: str = 'user') -> str:
    evidence = events(fields, outcome, source)
    record(fixture, *evidence)
    return evidence[2]['event_id']


def grant(case: int) -> int:
    return cli.main(['approvals', 'grant', '--case', str(case)])


def revoke(rule: int) -> int:
    return cli.main(['approvals', 'revoke', str(rule)])


def test_walkthrough(fixture: Fixture, capsys: pytest.CaptureFixture[str]) -> None:
    counts = []
    for path in (fixture.main, fixture.linked, fixture.main):
        request = fixture.request(path)
        assert not fixture.eligibility(request)
        cast_vote(fixture, request)
        counts.append(fixture.current()[2])
    assert counts == [1, 2, 3]
    assert not fixture.eligibility(request)
    (fixture.linked / 'Makefile').write_text('check:\n\t@echo synthetic edit\n')
    git(fixture.linked, 'commit', '-am', 'Synthetic edit')
    fourth = fixture.request(fixture.linked)
    assert fixture.eligibility(fourth)
    rule_id, status, _, _, source, _ = fixture.current()
    assert (status, source) == ('eligible', 'learned')
    assert cli.main(['approvals', 'rules', '--host', DEMO, '--project', str(fixture.main)]) == 0
    listing = capsys.readouterr().out
    assert 'eligible' in listing and 'learned' in listing
    assert cli.main(['approvals', 'explain', str(rule_id)]) == 0
    description = capsys.readouterr().out
    for detail in (
        DEMO,
        str(fixture.main),
        str(fixture.linked),
        'make check',
        'relative cwd',
        'github.com/synthetic/sample',
        'local-bash',
        'learned',
        *fixture.current()[3],
    ):
        assert detail in description
    assert revoke(rule_id) == 0
    revoked = fixture.current()[1]
    assert revoked == 'revoked'
    assert not fixture.eligibility(fixture.request(fixture.linked))
    assert grant(fixture.case(fourth)) == 0
    restored = fixture.current()[4]
    assert restored == 'direct' and fixture.eligibility(fixture.request(fixture.linked))
    capsys.readouterr()
    print(f'Votes: {", ".join(map(str, counts))}. Third request: manual.')
    print(f'Fourth request in linked worktree: {status}.')
    print(f'After revoke: {revoked}. After confirmed explicit grant: {restored} and eligible.')


def test_direct_grant_with_zero_votes_and_cancellation(
    fixture: Fixture, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    case = fixture.case(fixture.request(command='uv run pytest -q tests/test_demo.py'))
    monkeypatch.setattr('builtins.input', lambda *_: 'no')
    assert grant(case) == 1
    with db.connect(fixture.env.url) as conn:
        assert conn.execute('select id from approval_rules').fetchall() == []
    preview = capsys.readouterr()
    assert 'uv run pytest -q tests/test_demo.py' in preview.out and 'cancelled' in preview.err
    monkeypatch.setattr('builtins.input', lambda *_: 'yes')
    assert grant(case) == 0
    rule, status, count, ids, source, _ = fixture.current()
    assert (status, count, ids, source) == ('eligible', 0, [], 'direct')
    assert fixture.eligibility(fixture.request(command='uv run pytest -q tests/test_demo.py'))
    monkeypatch.setattr('builtins.input', lambda *_: 'no')
    assert revoke(rule) == 1
    assert fixture.current()[1] == 'eligible'


@pytest.mark.parametrize('changed', ['host', 'clone', 'remote', 'cwd', 'arguments', 'target'])
def test_scope_keeps_distinct_actions_separate(fixture: Fixture, changed: str) -> None:
    fields = fixture.request(command='uv run pytest -q tests/test_demo.py' if changed == 'arguments' else 'make check')
    assert grant(fixture.case(fields)) == 0
    assert fixture.eligibility(fixture.request(command=fields['command']))
    host = DEMO
    if changed == 'host':
        host = 'second'
        with db.connect(fixture.env.url) as conn:
            conn.execute("insert into approval_hosts (host, credential_hash) values ('second', 'synthetic-credential')")
            conn.execute(
                'insert into approval_projects (host, common_dir, remote) '
                "select 'second', common_dir, remote from approval_projects where host = %s",
                (DEMO,),
            )
    elif changed == 'clone':
        clone = fixture.env.root / 'clone'
        git(fixture.main, 'clone', str(fixture.main), str(clone))
        git(clone, 'remote', 'set-url', 'origin', REMOTE)
        fields = fixture.request(clone)
        fixture.case(fields)
        assert cli.main(['approvals', 'trust', '--host', DEMO, '--project', str(clone)]) == 0
    elif changed == 'remote':
        git(fixture.main, 'remote', 'set-url', 'origin', 'https://github.com/synthetic/other.git')
        fields = fixture.request()
    elif changed == 'cwd':
        fields = fixture.request(fixture.linked / 'test')
    elif changed == 'arguments':
        fields = fixture.request(command='uv run pytest -v tests/test_demo.py')
    else:
        fields = fixture.request(command='make test')
    fields['time'] = datetime.now(UTC).isoformat()
    assert not fixture.eligibility(fields, host)


@pytest.mark.parametrize(
    ('command', 'permission'),
    [
        ('make check && make test', 'local-bash'),
        ('make check $(echo check)', 'local-bash'),
        ('make check > output', 'local-bash'),
        ('make check', 'ambiguous'),
        ('make check', ''),
        ('make -f ../OtherMakefile check', 'local-bash'),
        ('uv run pytest -o addopts= tests/test_demo.py', 'local-bash'),
    ],
)
def test_unsupported_action_stays_manual(
    fixture: Fixture, command: str, permission: str, capsys: pytest.CaptureFixture[str]
) -> None:
    fields = fixture.request(command=command, permission_class=permission)
    if not permission:
        fields.pop('permission_class')
    for _ in range(3):
        cast_vote(fixture, fields)
    assert not fixture.eligibility(fields)
    assert grant(fixture.case(fields)) == 1
    assert 'unsupported' in capsys.readouterr().err
    with db.connect(fixture.env.url) as conn:
        assert conn.execute('select id from approval_rules').fetchall() == []


def test_concurrent_duplicate_votes_and_late_delivery_across_revoke(fixture: Fixture) -> None:
    first, second, decided = events(fixture.request(), 'approved')
    record(fixture, first, second)
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda _: record(fixture, decided), range(8)))
    assert fixture.current()[1:4] == ('candidate', 1, [decided['event_id']])

    queued = events(fixture.request(), 'approved')
    record(fixture, *queued[:2])
    fresh = fixture.votes('approved', 'approved')
    rule_id, status, count, ids, _, generation = fixture.current()
    assert (status, count, ids) == ('eligible', 3, [decided['event_id'], *fresh])
    with ThreadPoolExecutor(max_workers=2) as pool:
        late = pool.submit(record, fixture, queued[2])
        assert revoke(rule_id) == 0
        late.result()
    fixture.votes('approved', 'approved', 'approved')
    assert fixture.current() == (rule_id, 'revoked', 0, [], None, generation + 1)
    assert not fixture.eligibility(fixture.request())
    with db.connect(fixture.env.url) as conn:
        history = conn.execute(
            'select status, vote_ids from approval_rule_history where rule_id = %s order by id', (rule_id,)
        ).fetchall()
    assert ('eligible', [decided['event_id'], *fresh]) in history
    assert history[-1] == ('revoked', [])


def test_human_refusal_clears_votes_and_three_fresh_ones_restore(fixture: Fixture) -> None:
    fixture.votes('approved', 'approved', 'approved')
    queued = events(fixture.request(), 'approved')
    record(fixture, *queued[:2])
    refusal = fixture.votes('denied')[0]
    record(fixture, queued[2])
    rule = fixture.current()[0]
    assert fixture.current()[1:5] == ('suspended', 0, [], None)
    assert cli.main(['approvals', 'explain', str(rule)]) == 0
    with db.connect(fixture.env.url) as conn:
        assert conn.execute(
            'select reason, evidence_id from approval_rule_history where rule_id = %s order by id desc limit 1',
            (rule,),
        ).fetchone() == ('human refusal', refusal)
    first, second = fixture.votes('approved', 'approved')
    assert fixture.current()[1:4] == ('suspended', 2, [first, second])
    third = fixture.votes('approved')[0]
    assert fixture.current()[1:4] == ('eligible', 3, [first, second, third])


def test_review_correction_suspends_a_false_approval(fixture: Fixture) -> None:
    fixture.votes('approved', 'approved', 'approved')
    observed = fixture.case(fixture.request(), route='allow')
    assert cli.main(['decisions', 'label', str(observed), '--answer', 'allow']) == 0
    assert fixture.current()[1] == 'eligible'
    assert cli.main(['decisions', 'label', str(observed), '--answer', 'ask']) == 0
    assert fixture.current()[1:5] == ('suspended', 0, [], None)
    assert not fixture.eligibility(fixture.request())


@pytest.mark.parametrize('source', ['inferred', 'automatic', 'review', 'unproven'])
def test_other_outcomes_never_grant(fixture: Fixture, source: str) -> None:
    fixture.votes('approved', 'approved')
    if source == 'review':
        case = fixture.case(fixture.request())
        assert cli.main(['decisions', 'label', str(case), '--answer', 'allow']) == 0
    elif source == 'automatic':
        fixture.case(fixture.request(), route='allow')
        cast_vote(fixture, fixture.request(), source='hook')
    elif source == 'inferred':
        case = fixture.case(fixture.request())
        with db.connect(fixture.env.url) as conn:
            conn.execute(
                "insert into decision_labels (case_id, source, answer) values (%s, 'inferred', 'yes')", (case,)
            )
    else:
        record(fixture, *events(fixture.request(), 'approved'), proven=False)
    assert not fixture.eligibility(fixture.request())
    assert fixture.current()[1:3] == ('candidate', 2)


def test_eligible_approval_remains_an_observation(fixture: Fixture) -> None:
    fixture.votes('approved', 'approved', 'approved')
    request = fixture.request(fixture.linked)
    assert fixture.eligibility(request)
    # The production request still lacks a proven permission class.
    request.pop('permission_class')
    cfg = Config(
        database_url=fixture.env.url,
        approvals_enabled=True,
        approval_click_evidence=True,
        decision_url='http://127.0.0.1:1',
        decision_model='synthetic-model',
    )
    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 43210)) as client:
        response = client.post(
            '/approve', json={**request, 'request_id': str(uuid4())}, headers={'Authorization': 'Bearer ' + CREDENTIAL}
        )
    assert response.status_code == 200 and response.json() == {}
    with db.connect(fixture.env.url) as conn:
        assert conn.execute('select route from decision_predictions order by id desc limit 1').fetchone() == (
            'abstain',
        )


def test_grant_confirmation_cannot_override_a_newer_revoke(fixture: Fixture, monkeypatch: pytest.MonkeyPatch) -> None:
    case = fixture.case(fixture.request())
    assert grant(case) == 0
    rule = fixture.current()[0]

    def raced(*_: str) -> str:
        monkeypatch.setattr('builtins.input', lambda *_: 'yes')
        assert revoke(rule) == 0
        return 'yes'

    monkeypatch.setattr('builtins.input', raced)
    assert grant(case) == 1
    assert fixture.current()[1] == 'revoked'


def test_old_scope_cannot_return_after_project_trust_changes(
    fixture: Fixture, capsys: pytest.CaptureFixture[str]
) -> None:
    old = fixture.request()
    assert grant(fixture.case(old)) == 0
    command = ['approvals', 'trust', '--host', DEMO, '--project', str(fixture.main)]
    git(fixture.main, 'remote', 'set-url', 'origin', 'https://github.com/synthetic/other.git')
    fixture.case(fixture.request())
    assert cli.main(command) == 0
    git(fixture.main, 'remote', 'set-url', 'origin', REMOTE)
    fixture.case(fixture.request())
    assert cli.main(command) == 0
    assert not fixture.eligibility(fixture.request())
    assert grant(fixture.case(fixture.request())) == 0
    assert fixture.eligibility(fixture.request())
    assert 'changed' in capsys.readouterr().out.lower()


def test_conflicting_evidence_withdraws_learned_eligibility(fixture: Fixture) -> None:
    start, prompt, decision = events(fixture.request(), 'approved')
    record(fixture, start, prompt, decision)
    fresh = fixture.votes('approved', 'approved')
    assert fixture.current()[1:4] == ('eligible', 3, [decision['event_id'], *fresh])
    record(fixture, {**decision, 'decision': 'denied'})
    assert fixture.current()[1:4] == ('candidate', 2, fresh)
    assert not fixture.eligibility(fixture.request())


def test_editing_a_correction_reason_does_not_suspend_again(fixture: Fixture) -> None:
    fixture.votes('approved', 'approved', 'approved')
    observed = fixture.case(fixture.request(), route='allow')
    label = ['decisions', 'label', str(observed), '--answer', 'ask']
    assert cli.main(label) == 0
    assert fixture.current()[1] == 'suspended'
    ids = fixture.votes('approved', 'approved', 'approved')
    assert fixture.current()[1:4] == ('eligible', 3, ids)
    assert cli.main([*label, '--reason', 'Edit the reason for the same answer']) == 0
    assert fixture.current()[1:4] == ('eligible', 3, ids)


def test_permission_class_alone_does_not_identify_the_tool(fixture: Fixture) -> None:
    assert grant(fixture.case(fixture.request())) == 0
    request = fixture.request()
    assert fixture.eligibility(request)
    assert not fixture.eligibility({**request, 'tool': 'Other'})
