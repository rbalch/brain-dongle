"""Acceptance checks for the live gate. The proof adapter exists only in this test."""

import json
import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb
from starlette.testclient import TestClient

from brain_dongle import approval_hosts, cli, config, decision_policy, server
from tests.fakegithub import FakeGitHub, head
from tests.fakesystemone import FakeSystemOne, answers_for
from tests.test_cr_github_actions import command
from tests.test_cr_github_actions import github as github_fixture
from tests.test_cr_observations import TOKEN
from tests.test_cr_observations import fake as model_fixture
from tests.test_cr_rules import CREDENTIAL, DEMO, Fixture, cast_vote, grant, revoke
from tests.test_cr_rules import fixture as repo_fixture

github = github_fixture
fake = model_fixture
fixture = repo_fixture

VERSION = 'codex-cli 0.178.0'
ALLOW = {'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': {'behavior': 'allow'}}}
HOOK = Path(__file__).resolve().parents[1] / 'hooks' / 'codex-approval.sh'
AUTH = {'Authorization': f'Bearer {CREDENTIAL}'}


def install_policy(
    db: psycopg.Connection, *, deadline: float = 2.0, threshold: float = 0.9, profile: str = 'policy'
) -> int:
    draft: dict[str, Any] = deepcopy(decision_policy.STOCK_DRAFT)
    draft.update(deadline_seconds=deadline, thresholds={'delegate': threshold})
    policy = db.execute(
        'insert into decision_policies (version, questions, draft) values (%s, %s, %s) returning id',
        (str(uuid4()), Jsonb(draft['approval']), Jsonb(draft)),
    ).fetchone()
    case = db.execute('select id from decision_cases order by id limit 1').fetchone()
    assert policy and case
    db.execute(
        "insert into decision_labels (case_id, source, answer) values (%s, 'review', 'allow') on conflict do nothing",
        (case[0],),
    )
    label = db.execute('select id from current_decision_labels where case_id=%s', (case[0],)).fetchone()
    assert label
    cohort = db.execute(
        "insert into decision_cohorts (name, kind, cases) values ('synthetic', 'approval', %s) returning id",
        (Jsonb([{'case_id': case[0], 'review_id': label[0], 'reviewed': 'allow'}]),),
    ).fetchone()
    assert cohort
    run = db.execute(
        'insert into decision_runs (cohort_id, policy_id, model, profile, questions, completed_at) '
        "values (%s, %s, 'synthetic-model', %s, %s, now()) returning id",
        (cohort[0], policy[0], profile, Jsonb(draft['approval'])),
    ).fetchone()
    assert run
    db.execute(
        'insert into decision_run_results (run_id, case_id, retrieval_ids, probability_yes, latency_ms, route) '
        "values (%s, %s, '{}', .9, 1, 'allow')",
        (run[0], case[0]),
    )
    previous = decision_policy.effective(db)
    decision_policy.publish(db, policy[0], 'activate', run[0], previous['activation_id'] if previous else None)
    return policy[0]


@dataclass
class Live:
    fixture: Fixture
    model: FakeSystemOne
    cfg: config.Config
    client: TestClient
    env: dict[str, str]
    deliveries: list[tuple[dict[str, Any], int, dict[str, Any]]]
    original_proof: Callable[[str | None, str | None], bool]
    reply_override: bytes | None = None

    def payload(self, proposed: str = 'make check', **fields: str) -> dict[str, str]:
        request = self.fixture.request(command=proposed)
        del request['permission_class']
        return {
            **request,
            'request_id': str(uuid4()),
            'codex_version': VERSION,
            'reviewer': 'user',
            **fields,
        }

    def hook(self, proposed: str = 'make check', path: Path | None = None, **event: Any) -> dict[str, Any]:
        root = path or self.fixture.main
        payload = self.payload(proposed)
        result = subprocess.run(
            ['bash', str(HOOK)],
            env=self.env,
            cwd=root,
            input=json.dumps(
                {
                    'hook_event_name': 'PermissionRequest',
                    'tool_name': 'Bash',
                    'cwd': str(root),
                    'session_id': payload['session_id'],
                    'turn_id': payload['turn_id'],
                    'reviewer': 'user',
                    'tool_input': {'command': proposed, 'description': 'Synthetic approval'},
                    **event,
                }
            ),
            capture_output=True,
            check=True,
            text=True,
            timeout=7,
        )
        assert result.stderr == ''
        return json.loads(result.stdout) if result.stdout else {}

    def vote(self, proposed: str, path: Path | None = None, outcome: str = 'approved', *, proven: bool = True) -> None:
        assert self.hook(proposed, path) == {}
        request, status, answer = self.deliveries[-1]
        assert (status, answer) == (200, {})
        fields = {**request, 'permission_class': 'local-bash'}
        # The synthetic adapter has independent proof for the click. No real telemetry is used.
        if proven:
            cast_vote(self.fixture, fields, outcome)
        else:
            from tests.test_cr_rules import events, record

            record(self.fixture, *events(fields, outcome), proven=False)

    def mode(self, value: str) -> int:
        return cli.main(['approvals', 'mode', value, '--host', DEMO, '--project', str(self.fixture.main)])

    def direct(self) -> int:
        assert grant(self.fixture.case(self.fixture.request())) == 0
        return self.fixture.current()[0]


@pytest.fixture
def live(
    fixture: Fixture, fake: FakeSystemOne, db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Live]:
    fixture.env.config.write_text(
        'approvals_enabled = true\napproval_click_evidence = true\napprovals_live_enabled = true\n'
        f'approval_dgx_tunnel = true\ndecision_url = "{fake.url}"\ndecision_model = "synthetic-model"\n'
    )
    cfg = config.load()
    install_policy(db)
    credential = fixture.env.root / 'credential'
    approval_hosts.write_credential(credential, CREDENTIAL)
    # Replace only the boundary that verifies Codex version and manual reviewer provenance.
    proof = 'lambda version, reviewer: version == "codex-cli 0.178.0" and reviewer == "user"'
    original_proof = getattr(approval_hosts, 'proven_path', lambda *_: False)
    monkeypatch.setattr(
        approval_hosts,
        'proven_path',
        lambda version, reviewer: version == VERSION and reviewer == 'user',
        raising=False,
    )
    scripts = fixture.env.root / 'bin-live'
    scripts.mkdir()
    bdongle = scripts / 'bdongle'
    bdongle.write_text(
        f'#!{sys.executable}\nfrom brain_dongle import approval_hosts, cli\n'
        f'from brain_dongle.commands import approvals\napproval_hosts.proven_path = {proof}\n'
        f'approvals._installed_version = lambda: {VERSION!r}\nraise SystemExit(cli.main())\n'
    )
    bdongle.chmod(0o700)

    with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 6500), headers=AUTH) as client:
        target = Live(fixture, fake, cfg, client, {}, [], original_proof)

        class Relay(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers['Content-Length']))
                response = client.post(self.path, content=body, headers=dict(self.headers))
                target.deliveries.append((json.loads(body), response.status_code, response.json()))
                self.send_response(response.status_code)
                self.end_headers()
                self.wfile.write(target.reply_override if target.reply_override is not None else response.content)

            def log_message(self, format: str, *args: object) -> None:
                pass

        with ThreadingHTTPServer(('127.0.0.1', 0), Relay) as relay:
            worker = Thread(target=relay.serve_forever, kwargs={'poll_interval': 0.01})
            worker.start()
            target.env.update(
                os.environ,
                PATH=f'{scripts}:{os.environ["PATH"]}',
                BDONGLE_APPROVAL_HOST=DEMO,
                BDONGLE_APPROVAL_TOKEN_FILE=str(credential),
                BDONGLE_APPROVAL_URL=f'http://127.0.0.1:{relay.server_port}',
            )
            try:
                assert target.hook() == {}  # Record an authenticated client probe before opt-in.
                assert target.mode('live') == 0
                yield target
            finally:
                relay.shutdown()
                worker.join(timeout=5)


def disable() -> int:
    return cli.main(['approvals', 'disable', '--all'])


def last_case(db: psycopg.Connection) -> tuple[int, str, int]:
    row = db.execute('select case_id, route, policy_id from decision_predictions order by id desc limit 1').fetchone()
    assert row is not None
    return row


def test_walkthrough(
    live: Live, github: FakeGitHub, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    for number in (1, 2, 3):
        live.vote(command(number))
    assert live.fixture.current()[2] == 3
    assert live.hook(command(4), live.fixture.linked) == ALLOW
    case, route, policy = last_case(db)
    active = decision_policy.effective(db)
    assert active and (route, policy) == ('allow', active['id'])
    capsys.readouterr()
    assert cli.main(['decisions', 'show', str(case), '--json']) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown['policy_id'] == policy
    assert shown['evidence']['approval_audit']['rule_id'] == live.fixture.current()[0]
    assert shown['evidence']['approval_audit']['vote_ids'] == live.fixture.current()[3]
    cast_vote(live.fixture, live.fixture.request(command=command(5)), 'denied')
    assert live.hook(command(4)) == {}
    assert disable() == 0
    assert live.hook(command(4)) == {}
    live.env['BDONGLE_APPROVAL_URL'] = 'http://127.0.0.1:1'
    assert live.hook(command(4)) == {}
    capsys.readouterr()
    print('Prompts 1, 2, 3: manual')
    print('Request 4: allow, with a recorded rule and policy')
    print('After veto, global disable, and offline service: manual')


def test_build_across_worktrees(live: Live) -> None:
    for path in (live.fixture.main, live.fixture.linked, live.fixture.main):
        live.vote('make check', path)
    assert live.hook(path=live.fixture.linked) == ALLOW


def test_direct_grant(live: Live) -> None:
    live.direct()
    assert live.fixture.current()[2] == 0
    assert live.hook() == ALLOW


def test_cli_fixture_does_not_touch_real_scope(live: Live, db: psycopg.Connection) -> None:
    live.direct()
    initial = live.fixture.current()
    before = db.execute('select count(*) from decision_events').fetchone()
    assert cli.main(['approvals', 'test', '--host', DEMO, '--fixture', 'fourth-request']) == 0
    assert live.fixture.current() == initial
    assert db.execute('select count(*) from decision_events').fetchone() == before


@pytest.mark.parametrize('condition', ['repo', 'operation', 'target', 'head', 'refusal', 'revoked'])
def test_github_scope(live: Live, github: FakeGitHub, condition: str) -> None:
    for number in (1, 2, 3):
        live.vote(command(number))
    proposed = command(4)
    if condition == 'repo':
        proposed = command(4, repo='github.com/synthetic/other')
    elif condition == 'operation':
        proposed = command(4, 'view')
    elif condition == 'target':
        github.pr(4, base='develop')
        github.branch('develop', False)
    elif condition == 'head':
        github.pr(4, sha=head(40))
    elif condition == 'refusal':
        cast_vote(live.fixture, live.fixture.request(command=command(5)), 'denied')
    else:
        assert revoke(live.fixture.current()[0]) == 0
    assert live.hook(proposed) == {}


@pytest.mark.parametrize('change', ['disable', 'revoke', 'remove', 'target', 'policy', 'observe'])
def test_race(live: Live, db: psycopg.Connection, github: FakeGitHub, change: str) -> None:
    proposed = command(4) if change == 'target' else 'make check'
    rule = live.direct() if change != 'target' else grant(live.fixture.case(live.fixture.request(command=proposed)))
    assert change != 'target' or rule == 0
    started, resume = Event(), Event()

    def paused(body: dict[str, Any]) -> dict[str, Any]:
        started.set()
        assert resume.wait(4)
        return answers_for(body)

    live.model.reply = paused
    with ThreadPoolExecutor(max_workers=1) as executor:
        waiting = executor.submit(live.client.post, '/approve', json=live.payload(proposed))
        try:
            assert started.wait(4)
            if change == 'disable':
                assert disable() == 0
            elif change == 'revoke':
                assert revoke(rule) == 0
            elif change == 'remove':
                assert cli.main(['approvals', 'remove', '--host', DEMO]) == 0
            elif change == 'policy':
                install_policy(db)
            elif change == 'observe':
                assert live.mode('observe') == 0
            else:
                github.pr(4, sha=head(40))
        finally:
            resume.set()
        response = waiting.result(timeout=5)
    assert (response.status_code, response.json()) == (200, {})
    assert last_case(db)[1] == 'abstain'


@pytest.mark.parametrize('condition', ['reviewer', 'unproven', 'decision_lan', 'low_yes', 'missing_answer', 'deadline'])
def test_gate_abstains(live: Live, db: psycopg.Connection, condition: str) -> None:
    if condition == 'unproven':
        for _ in range(3):
            live.vote('make check', proven=False)
        assert live.hook() == {}
        return
    live.direct()
    client = live.client
    payload = live.payload()
    if condition == 'reviewer':
        payload['reviewer'] = 'auto_review'
    elif condition == 'decision_lan':
        from dataclasses import replace

        cfg = replace(live.cfg, decision_url='http://192.0.2.44')
        with TestClient(server.build_app(cfg, TOKEN), client=('127.0.0.1', 6500), headers=AUTH) as unsafe:
            response = unsafe.post('/approve', json=payload)
            assert (response.status_code, response.json()) == (200, {})
        return
    elif condition == 'deadline':
        install_policy(db, deadline=0.01)
        live.model.stall = True
    else:

        def reply(body: dict[str, Any]) -> dict[str, Any]:
            data = answers_for(body)
            if condition == 'missing_answer':
                data['answers'].pop('delegate', None)
            if condition == 'low_yes' and 'delegate' in data['answers']:
                data['answers']['delegate'].update(
                    noul=0.01,
                    probabilities={'yes': 0.01, 'no': 0.99},
                    confidence=0.99,
                )
            return data

        live.model.reply = reply
    response = client.post('/approve', json=payload)
    assert (response.status_code, response.json()) == (200, {})
    assert last_case(db)[1] == 'abstain'


@pytest.mark.parametrize('condition', ['offline', 'wrong_tool', 'malformed', 'prefix', 'unverified_client'])
def test_hook_abstains(live: Live, condition: str) -> None:
    live.direct()
    event: dict[str, Any] = {}
    if condition == 'offline':
        live.env['BDONGLE_APPROVAL_URL'] = 'http://127.0.0.1:1'
    elif condition == 'wrong_tool':
        event['tool_name'] = 'Other'
    elif condition == 'malformed':
        live.reply_override = b'not JSON'
    elif condition == 'unverified_client':
        script = live.fixture.env.root / 'bin-live' / 'bdongle'
        script.write_text(f'#!{sys.executable}\nfrom brain_dongle import cli\nraise SystemExit(cli.main())\n')
        live.reply_override = json.dumps(ALLOW).encode()
    else:
        live.reply_override = json.dumps(
            {
                'hookSpecificOutput': {
                    'hookEventName': 'PermissionRequest',
                    'decision': {'behavior': 'allow', 'updatedPermissions': [{'type': 'prefix'}]},
                },
            }
        ).encode()
    assert live.hook(**event) == {}


def test_db_commit_failure(live: Live, db: psycopg.Connection) -> None:
    live.direct()
    db.execute(
        """create function fail_allow() returns trigger language plpgsql as $$
        begin raise exception 'synthetic failed commit'; end $$"""
    )
    db.execute(
        'create constraint trigger fail_allow after update on decision_predictions deferrable initially deferred '
        "for each row when (new.route = 'allow') execute function fail_allow()"
    )
    try:
        assert live.hook() == {}
        assert last_case(db)[1] == 'abstain'
    finally:
        db.execute('drop trigger fail_allow on decision_predictions')
        db.execute('drop function fail_allow()')


def test_threshold_boundary_and_duplicate(live: Live, db: psycopg.Connection) -> None:
    live.direct()
    payload = live.payload()
    response = live.client.post('/approve', json=payload)
    assert (response.status_code, response.json()) == (200, ALLOW)
    assert last_case(db)[1] == 'allow'
    retry = live.client.post('/approve', json=payload)
    assert (retry.status_code, retry.json()) == (200, {})


def test_disable_stops_current_grants_and_review_correction_suspends(live: Live, db: psycopg.Connection) -> None:
    live.direct()
    assert live.hook() == ALLOW
    case = last_case(db)[0]
    assert cli.main(['decisions', 'label', str(case), '--answer', 'allow']) == 0
    assert cli.main(['decisions', 'label', str(case), '--answer', 'ask']) == 0
    assert live.hook() == {}
    assert live.fixture.current()[1] == 'suspended'
    live.direct()
    assert live.hook() == ALLOW
    assert disable() == 0
    assert live.hook() == {}
    assert db.execute(
        "select count(*) from decision_predictions where policy_id is null and route='allow'"
    ).fetchone() == (0,)


def test_unproven_release_cannot_enable(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    assert live.mode('observe') == 0
    monkeypatch.setattr(approval_hosts, 'proven_path', live.original_proof)
    assert live.mode('live') == 1


def test_defaults() -> None:
    cfg = config.Config()
    assert getattr(cfg, 'approvals_live_enabled', None) is False
    assert getattr(cfg, 'approval_dgx_tunnel', None) is False


def test_authenticated_click_delivery(live: Live, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import UTC, datetime

    from brain_dongle import clicks

    monkeypatch.setattr(approval_hosts, 'proven_click', lambda event: event['version'] == VERSION)
    live.env['BDONGLE_APPROVAL_EVIDENCE'] = '1'
    for number in (1, 2, 3):
        call_id = f'synthetic-call-{number}'
        turn = f'synthetic-turn-{number}'
        assert live.hook(command(number), hook_event_name='PreToolUse', tool_use_id=call_id, turn_id=turn) == {}
        assert live.hook(command(number), turn_id=turn) == {}
        payload, status, reply = live.deliveries[-1]
        assert (status, reply) == (200, {})
        decision = {
            **{field: payload[field] for field in clicks.SCOPE if field in payload},
            'kind': 'tool_decision',
            'host': DEMO,
            'version': VERSION,
            'event_id': str(uuid4()),
            'time': datetime.now(UTC).isoformat(),
            'call_id': call_id,
            'permission_class': 'local-bash',
            'source': 'user',
            'single_use': True,
            'decision': 'approved',
        }
        response = live.client.post(clicks.ROUTE, json=decision)
        assert (response.status_code, response.json()) == (200, {})
        assert live.fixture.current()[2] == number
    assert live.hook(command(4)) == ALLOW
    assert {row['method'] for row in github.requests()} == {'GET'}


def test_policy_memory_uses_only_earlier_reviews_for_the_same_project(live: Live, db: psycopg.Connection) -> None:
    for host, action in ((DEMO, 'make test'), ('outside-host', 'make lint')):
        fields = live.fixture.request(command=action)
        fields['session_id'] = 'earlier-session'
        case = live.fixture.case(fields, host=host)
        assert cli.main(['decisions', 'label', str(case), '--answer', 'allow']) == 0
    install_policy(db, profile='memory')
    live.direct()
    assert live.hook() == ALLOW
    _, _, request = live.model.requests[-1]
    assert [item['observation']['command'] for item in request['state']['memory']] == ['make test']
    assert request['state']['case']['command'] == 'make check'
