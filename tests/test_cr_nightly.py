"""Acceptance through the dream and recap CLIs with private synthetic evidence."""

import json
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import psycopg
import pytest

from brain_dongle import cli, decision_policy, dream, llm
from brain_dongle import db as storage
from brain_dongle.commands import dream as dream_cmd
from tests.conftest import CliEnv
from tests.fakeslack import FakeSlack
from tests.fakesystemone import answers_for
from tests.test_cr_advice import sample as seed_advice
from tests.test_cr_extract import OPTIONS, QUESTION, build, seed
from tests.test_cr_outcomes import delivery
from tests.test_cr_outcomes import seed as seed_opportunity
from tests.test_cr_review import add_case
from tests.test_cr_screen import Services
from tests.test_cr_screen import services as screen_services
from tests.test_dream import REMEMBER_REPLY, filed, queue_remembered
from tests.test_lessons import mk_lesson
from tests.test_recap import event

services = screen_services

DREAM = ['dream', '--limit', '10', '--until', '07:00']
PREVIEW = ['decisions', 'recap', '--preview']
MARKERS = ('NIGHT-COMMAND', 'NIGHT-TRANSCRIPT', 'NIGHT-HOST', 'NIGHT-PROJECT', 'NIGHT-REASON', 'NIGHT-LESSON')


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch, services: Services) -> list[datetime]:
    local = datetime.now().astimezone()
    clock = [local.replace(hour=6, minute=59, second=0, microsecond=0)]
    monkeypatch.setattr(dream_cmd, 'now', lambda: clock[0])
    return clock


@pytest.fixture
def slack(cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    fake = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url)
    secrets = cli_env.root / 'secrets.toml'
    secrets.write_text('slack_bot_token = "xoxb-synthetic"\n')
    with cli_env.config.open('a') as stream:
        stream.write(f'secrets_file = "{secrets}"\nslack_channel = "CFAKE00001"\n')
    yield fake
    fake.close()


def enable(services: Services) -> None:
    with services.config.config.open('a') as stream:
        stream.write('decision_nightly = true\n')


def proposed_choices(services: Services, number: int = 1) -> None:
    for i in range(number):
        seed(services.db, 'codex', 'planning', project=f'/synthetic/{MARKERS[3]}-{i}')
    build(services.db)
    services.inkling.llm.replies['decision_extract'] = [
        {
            'contains': '[planning]',
            'reply': {'choices': [{'question': QUESTION, 'category': 'planning', 'options': OPTIONS}]},
        },
        {'reply': {'choices': []}},
    ]
    services.decision.reply = answers_for


def decisions(capsys: pytest.CaptureFixture[str], *args: str) -> Any:
    capsys.readouterr()
    assert cli.main(['decisions', *args, '--json']) == 0
    return json.loads(capsys.readouterr().out)


def preview(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert cli.main(PREVIEW) == 0
    captured = capsys.readouterr()
    assert captured.err == ''
    return captured.out


def misses(conn: psycopg.Connection) -> list[int]:
    ids = [add_case(conn, command=MARKERS[0], route='allow', confidence=0.99) for _ in range(3)]
    conn.execute(
        'insert into decision_labels (case_id, source, answer, reason) '
        "select unnest(%s::bigint[]), 'review', 'ask', %s",
        (ids, MARKERS[4]),
    )
    return ids


def coding_ids(conn: psycopg.Connection) -> list[int]:
    return [r[0] for r in conn.execute("select id from decision_cases where kind = 'coding' order by id")]


def advisory_ids(conn: psycopg.Connection) -> list[int]:
    return [
        r[0] for r in conn.execute("select id from decision_cases where kind in ('evidence', 'merges') order by id")
    ]


def test_walkthrough(
    services: Services, clock: list[datetime], slack: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    enable(services)
    conn = services.db
    proposed_choices(services)
    seed_advice(services)
    sid = str(uuid4())
    seed_opportunity(conn, sid)
    delivery(conn, sid)
    evidence = misses(conn)
    for i in range(12):
        add_case(conn, command=f'auto-{i}', route='allow', confidence=0.99)
    uncertain = add_case(conn, command='unknown-auto', route='allow', confidence=0.51)
    active = decision_policy.effective(conn)
    assert active is not None

    assert cli.main(DREAM) == 0
    coding, advice = coding_ids(conn), advisory_ids(conn)
    outcomes = conn.execute('select id from lesson_outcomes order by id').fetchall()
    assert len(coding) == 1 and len(advice) >= 2 and len(outcomes) == 1
    pending = preview(capsys)
    queue = decisions(capsys, 'review', '--queue', 'policy')
    suggestions = [row for row in queue if row['kind'] == 'policy-suggestion']
    assert len(suggestions) == 1
    assert suggestions[0]['case_ids'] == evidence
    assert suggestions[0]['suggestion']
    audit_ids = [row['id'] for row in queue if row['kind'] == 'audit']
    assert 0 < len(audit_ids) < 12 and uncertain not in audit_ids
    status = decisions(capsys, 'status')
    assert all(status['nightly'][stage]['last_success'] for stage in ('extraction', 'advice', 'opportunities', 'audit'))
    assert status['queues']['false-approvals'] == 3 and status['queues']['uncertain'] >= 1
    calls = len(services.decision.requests)

    assert cli.main(DREAM) == 0
    assert coding_ids(conn) == coding and advisory_ids(conn) == advice
    assert conn.execute('select id from lesson_outcomes order by id').fetchall() == outcomes
    assert len(services.decision.requests) == calls
    assert decisions(capsys, 'review', '--queue', 'policy') == queue
    assert preview(capsys) == pending and 'decisions:' in pending
    assert decision_policy.effective(conn) == active
    assert slack.calls == []
    print(f'Unchanged counts after two dreams: choices {len(coding)}, advice {len(advice)}, outcomes {len(outcomes)}')
    print(f'Policy suggestions {len(suggestions)}, evidence cases {len(evidence)}, audit sample {len(audit_ids)}')
    print(pending.strip())
    print(f'Slack posts {len(slack.calls)}')


def test_disabled_keeps_inkling_and_explicit_remember(services: Services, clock: list[datetime]) -> None:
    proposed_choices(services)
    services.inkling.llm.replies['remember'] = REMEMBER_REPLY
    queue_remembered(services.db)
    assert cli.main(DREAM) == 0
    assert coding_ids(services.db) == []
    assert 'decision_extract' not in services.inkling.llm.names()
    assert 'screen' in services.inkling.llm.names()
    assert len(filed(services.db)) == 1 and filed(services.db)[0][1]


@pytest.mark.parametrize('load', [1, None], ids=['busy', 'unreadable'])
def test_waits_before_new_work(
    services: Services, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, load: int | None
) -> None:
    proposed_choices(services)
    assert cli.main(DREAM) == 0
    enable(services)
    pending = iter((load, 0))
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        assert coding_ids(services.db) == []
        waits.append(seconds)

    monkeypatch.setattr(dream_cmd, 'sleep', sleep)
    monkeypatch.setattr(llm, 'running', lambda _url: next(pending, 0))
    assert cli.main(['dream', '--limit', '1', '--until', '07:00']) == 0
    assert waits and len(coding_ids(services.db)) == 1


def test_deadline_while_waiting(
    services: Services, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    proposed_choices(services)
    assert cli.main(DREAM) == 0
    capsys.readouterr()
    enable(services)
    monkeypatch.setattr(llm, 'running', lambda _url: None)
    probes: list[str] = []

    def sleep(seconds: float) -> None:
        probes.append('wait')
        clock[0] += timedelta(minutes=1)

    monkeypatch.setattr(dream_cmd, 'sleep', sleep)
    assert cli.main(['dream', '--limit', '1', '--until', '07:00']) == 0
    assert probes == ['wait']
    assert 'stopped at --until 07:00' in capsys.readouterr().out
    assert 'decision_extract' not in services.inkling.llm.names()
    assert services.decision.requests == []
    nightly = decisions(capsys, 'status')['nightly']
    assert all(nightly[stage]['skip_reason'] == 'deadline' for stage in nightly)


def test_interruption_and_resume(
    services: Services, clock: list[datetime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    enable(services)
    proposed_choices(services, 2)
    start = clock[0]

    def interrupt() -> datetime:
        if coding_ids(services.db):
            raise KeyboardInterrupt
        return start

    monkeypatch.setattr(dream_cmd, 'now', interrupt)
    with pytest.raises(KeyboardInterrupt):
        cli.main(DREAM)
    completed = coding_ids(services.db)
    assert len(completed) == 1
    assert services.inkling.llm.names().count('decision_extract') == 1
    assert services.db.execute('select count(*) from decision_extraction_scans').fetchone() == (1,)

    monkeypatch.setattr(dream_cmd, 'now', lambda: start)
    assert cli.main(DREAM) == 0
    assert len(coding_ids(services.db)) == 2 and coding_ids(services.db)[:1] == completed
    assert services.inkling.llm.names().count('decision_extract') == 2
    assert decisions(capsys, 'status')['nightly']['extraction']['last_success']


def test_concurrent_dream_keeps_the_same_lock(services: Services, clock: list[datetime]) -> None:
    enable(services)
    proposed_choices(services)
    with storage.connect(services.config.url) as other:
        other.execute(f'select pg_advisory_lock({dream.LOCK_KEY_SQL})')
        assert cli.main(DREAM) == 1
        assert services.inkling.llm.requests == [] and services.decision.requests == []
    assert cli.main(DREAM) == 0
    assert len(coding_ids(services.db)) == 1


def test_empty_preview_is_read_only(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    before = db.execute('select count(*) from dream_runs').fetchone()
    assert preview(capsys) == ''
    assert db.execute('select count(*) from dream_runs').fetchone() == before
    assert not db.execute('select 1 from dream_runs where recapped_at is not null').fetchone()


def test_recap_private_dry_run_retry_and_quiet_night(
    services: Services,
    clock: list[datetime],
    slack: FakeSlack,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    enable(services)
    proposed_choices(services)
    conn = services.db
    ids = misses(conn)
    conn.execute(
        'update decision_events set host = %s where id in (select event_id from decision_cases where id = any(%s))',
        (MARKERS[2], ids),
    )
    sid = str(uuid4())
    episode_id = seed_opportunity(conn, sid, host=MARKERS[2])
    conn.execute('update episodes set ask_text = %s where id = %s', (MARKERS[1], episode_id))
    lesson = mk_lesson(conn, MARKERS[5])
    serve = delivery(conn, sid, host=MARKERS[2], lesson=lesson)
    conn.execute(
        "update serve_lessons set lesson_snapshot = jsonb_set(lesson_snapshot, '{rule}', to_jsonb(%s::text))"
        ' where serve_id = %s',
        (MARKERS[5], serve),
    )

    assert cli.main(DREAM) == 0
    event(conn, mk_lesson(conn, 'Ordinary synthetic lesson text.'), 'new')
    pending = preview(capsys)
    assert cli.main(['recap', '--dry-run']) == 0
    dry = capsys.readouterr().out
    assert pending.strip() in dry and 'Ordinary synthetic lesson text.' in dry
    assert slack.calls == []
    assert not conn.execute('select 1 from dream_runs where recapped_at is not null').fetchone()

    failed = FakeSlack(error='synthetic_failure')
    try:
        with monkeypatch.context() as patch:
            patch.setenv('BDONGLE_SLACK_API_URL', failed.url)
            assert cli.main(['recap']) == 1
        assert len(failed.calls) == 1
        assert preview(capsys) == pending
        assert not conn.execute('select 1 from dream_runs where recapped_at is not null').fetchone()
    finally:
        failed.close()
    assert cli.main(['recap']) == 0
    assert len(slack.calls) == 1
    method, fields, _ = slack.calls[0]
    assert method == 'chat.postMessage'
    text = fields['text']
    assert pending.strip() in text and 'Ordinary synthetic lesson text.' in text
    assert all(marker not in pending + text for marker in MARKERS)
    assert preview(capsys) == ''

    assert cli.main(['recap']) == 0
    assert cli.main(DREAM) == 0
    assert cli.main(['recap']) == 0
    assert len(slack.calls) == 1


def test_limit_leaves_unprocessed_inputs_for_next_dream(services: Services, clock: list[datetime]) -> None:
    enable(services)
    proposed_choices(services, 2)
    limited = ['dream', '--limit', '1', '--until', '07:00']
    assert cli.main(limited) == 0
    first = coding_ids(services.db)
    assert len(first) == 1
    assert cli.main(limited) == 0
    assert len(coding_ids(services.db)) == 2 and coding_ids(services.db)[:1] == first
    assert services.inkling.llm.names().count('decision_extract') == 2


def test_model_error_reports_and_retries(
    services: Services, clock: list[datetime], capsys: pytest.CaptureFixture[str]
) -> None:
    proposed_choices(services)
    assert cli.main(DREAM) == 0
    enable(services)
    services.inkling.llm.fail_from = len(services.inkling.llm.requests) + 1
    assert cli.main(DREAM) == 0
    assert coding_ids(services.db) == []
    stage = decisions(capsys, 'status')['nightly']['extraction']
    assert stage['errors'] == 1 and stage['last_success'] is None
    services.inkling.llm.fail_from = None
    assert cli.main(DREAM) == 0
    assert len(coding_ids(services.db)) == 1
    stage = decisions(capsys, 'status')['nightly']['extraction']
    assert stage['errors'] == 0 and stage['last_success']
