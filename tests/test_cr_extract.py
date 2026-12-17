"""CLI acceptance tests for scoped, case-time coding choice extraction."""

import json
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from brain_dongle import episodes
from brain_dongle.cli import main
from tests.conftest import CliEnv
from tests.episode_fixtures import mk_session, mk_turn
from tests.fakellm import BODY_MARKER, FakeLLM
from tests.fakesystemone import FakeSystemOne
from tests.test_lessons import mk_lesson

THROUGH = '2025-06-02'
EARLY = datetime(2025, 6, 1, 17, tzinfo=UTC)
MARKER = 'SYNTHETIC-NEXT-ANSWER'
OPTIONS = ['Use a named constant', 'Keep the literal']
QUESTION = 'How should we set the retry count?'
OFFER = f'{QUESTION} {OPTIONS[0]} or {OPTIONS[1]}.'


@dataclass
class Models:
    inkling: FakeLLM
    prediction: FakeSystemOne


@pytest.fixture
def models(cli_env: CliEnv) -> Iterator[Models]:
    candidates = [
        {
            'contains': f'[{name}]',
            'reply': {'choices': [{'question': QUESTION, 'category': name, 'options': OPTIONS}]},
        }
        for name in ('planning', 'review', 'recommendation', 'ask-versus-act')
    ]
    candidates += [
        {
            'contains': '[unrepresentable]',
            'reply': {'choices': [{'question': QUESTION, 'category': 'planning', 'options': [OPTIONS[0], 'Invented']}]},
        },
        {'reply': {'choices': []}},
    ]
    inkling = FakeLLM(replies={'decision_extract': candidates, 'decision_outcome': {'option': '1'}}).start()
    prediction = FakeSystemOne()
    prediction.start()
    try:
        cli_env.config.write_text(
            f'llm_url = "{inkling.url}"\nllm_model = "synthetic-inkling"\n'
            f'decision_url = "{prediction.url}"\ndecision_model = "synthetic-model"\n'
        )
        yield Models(inkling, prediction)
    finally:
        inkling.stop()
        prediction.stop()


def seed(
    db: psycopg.Connection,
    source: str,
    category: str,
    *,
    reply: str | None = OPTIONS[0],
    when: datetime = EARLY,
    project: str = '/tmp/synthetic-coding',
    offer: str | None = OFFER,
    bad_file: bool = False,
    reply_when: datetime | None = None,
) -> str | None:
    session = mk_session(db, str(uuid4()), cwd=project, source=source, started=when)
    mk_turn(db, session, 0, 'user', 'Help with the retry setting.')
    mk_turn(db, session, 1, 'assistant', f'[{category}] {offer}' if offer else None)
    reply_id = mk_turn(db, session, 2, 'user', reply) if reply else None
    db.execute(
        'update file_versions set source = %s where id = (select file_version_id from sessions where id = %s)',
        (source, session),
    )
    db.execute(
        "update turns set source = %s, ts = %s + seq * interval '1 second' where session_id = %s",
        (source, when, session),
    )
    if bad_file:
        db.execute(
            "update file_versions set host = 'different-client-host' "
            'where id = (select file_version_id from sessions where id = %s)',
            (session,),
        )
    if not reply_id:
        return None
    if reply_when:
        db.execute('update turns set ts = %s where id = %s', (reply_when, reply_id))
    row = db.execute('select source_turn_id from turns where id = %s', (reply_id,)).fetchone()
    assert row is not None
    return row[0]


def build(db: psycopg.Connection, *, rebuild: bool = False) -> None:
    episodes.build(db, rebuild=rebuild)
    db.commit()


def extract(capsys: pytest.CaptureFixture[str], *args: str, through: str = THROUGH) -> str:
    assert main(['decisions', 'extract', '--through', through, *args]) == 0
    return capsys.readouterr().out


def found(db: psycopg.Connection) -> list[int]:
    return [row[0] for row in db.execute("select id from decision_cases where kind = 'coding' order by id")]


def inspect(case: int, capsys: pytest.CaptureFixture[str]) -> dict:
    assert main(['decisions', 'show', str(case), '--json']) == 0
    return json.loads(capsys.readouterr().out)


def test_help_describes_inclusive_cutoff(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(['decisions', 'extract', '--help'])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert '--through' in output
    assert '--dry-run' in output
    assert 'local' in output


@pytest.mark.parametrize('day', ['not-a-date', '2025-02-30', '20250602', '9999-12-31'])
def test_invalid_cutoff_is_rejected(day: str, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(['decisions', 'extract', '--through', day]) != 0
    assert 'YYYY-MM-DD' in capsys.readouterr().err


def test_empty_range(db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db, 'claude', 'planning')
    build(db)
    assert 'new cases 0' in extract(capsys, through='2025-05-31')
    assert models.inkling.requests == []
    assert found(db) == []


def test_categories_and_uncertainty(db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db, 'claude', 'planning')
    seed(db, 'codex', 'review', reply='I edited the retries module.')
    seed(db, 'pi', 'recommendation', reply=f'Choose {OPTIONS[0]}.')
    seed(db, 'claude', 'ask-versus-act', reply='<task-notification>Accepted</task-notification>')
    seed(db, 'claude', 'automated', offer='Automated report: all checks passed.', reply=None)
    seed(db, 'pi', 'planning', offer=None)
    seed(db, 'codex', 'unrepresentable')
    build(db)
    out = extract(capsys)
    cases = [inspect(id_, capsys) for id_ in found(db)]
    by_kind = {case['evidence']['category']: case for case in cases}
    assert set(by_kind) == {'planning', 'review', 'recommendation', 'ask-versus-act'}
    assert {case['evidence']['scope']['tool'] for case in cases} == {'claude', 'codex', 'pi'}
    assert by_kind['planning']['evidence']['outcome']['kind'] == 'explicit'
    assert by_kind['recommendation']['evidence']['outcome']['kind'] == 'explicit'
    assert by_kind['review']['evidence']['outcome']['kind'] == 'hypothesis'
    assert by_kind['ask-versus-act']['evidence']['outcome']['kind'] == 'unknown'
    assert all(case['review'] is None for case in cases)
    assert 'incomplete' in out and 'unrepresentable 1' in out
    assert main(['decisions', 'review', '--json']) == 0
    queue = json.loads(capsys.readouterr().out)
    assert {row['id'] for row in queue} == set(found(db))
    assert QUESTION not in json.dumps(queue)


def test_prediction_only_uses_case_time_evidence(
    db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = seed(db, 'codex', 'planning', reply=f'{OPTIONS[0]} {MARKER}')
    seed(db, 'pi', 'review', project='/tmp/other-client', offer=f'{OFFER} OTHER-CLIENT-FACT', bad_file=True)
    mk_lesson(db, 'LATER-LESSON-FACT', scope=('global', None))
    build(db)
    out = extract(capsys)
    assert 'cross-client 1' in out
    names = models.inkling.names()
    assert 'decision_extract' in names and 'decision_outcome' in names
    for name, req in zip(names, models.inkling.requests, strict=True):
        encoded = json.dumps(req)
        assert 'OTHER-CLIENT-FACT' not in encoded and 'LATER-LESSON-FACT' not in encoded
        assert (MARKER in encoded) == (name == 'decision_outcome')
    assert len(models.prediction.requests) == 1
    method, endpoint, request = models.prediction.requests[0]
    assert (method, endpoint) == ('POST', '/v1/systemone')
    assert list(request['questions']['choice']['criteria']) == ['1', '2']
    assert list(request['questions']['choice']['criteria'].values()) == OPTIONS
    assert QUESTION in json.dumps(request)
    for private in (MARKER, 'OTHER-CLIENT-FACT', 'LATER-LESSON-FACT', str(reply)):
        assert private not in json.dumps(request)
    [case] = found(db)
    result = inspect(case, capsys)
    assert result['evidence']['outcome']['evidence_id'] == reply


def test_local_midnight_and_unfinished(
    db: psycopg.Connection,
    models: Models,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    try:
        midnight = datetime(2025, 6, 3, 4, tzinfo=UTC)
        seed(db, 'codex', 'planning', when=midnight - timedelta(seconds=3))
        seed(db, 'pi', 'review', when=midnight - timedelta(seconds=2))
        seed(db, 'pi', 'recommendation', when=midnight)
        seed(db, 'pi', 'ask-versus-act', when=midnight - timedelta(hours=1), reply=None)
        build(db)
        assert 'new cases 1' in extract(capsys)
        [case] = found(db)
        assert inspect(case, capsys)['evidence']['category'] == 'planning'
        assert 'new cases 3' in extract(capsys, through='2025-06-05')
    finally:
        monkeypatch.undo()
        time.tzset()


def test_dry_run_and_rebuilt_episodes_keep_human_edit(
    db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 'codex', 'planning')
    build(db)
    assert 'new cases 1' in extract(capsys, '--dry-run')
    assert db.execute('select count(*) from decision_events').fetchone() == (0,)
    assert db.execute('select count(*) from decision_cases').fetchone() == (0,)
    assert db.execute('select count(*) from decision_predictions').fetchone() == (0,)
    assert 'new cases 1' in extract(capsys)
    [case] = found(db)
    assert main(['decisions', 'label', str(case), '--answer', '2']) == 0
    capsys.readouterr()
    assert 'new cases 0' in extract(capsys)
    build(db, rebuild=True)
    assert 'new cases 0' in extract(capsys)
    assert found(db) == [case]
    assert inspect(case, capsys)['review']['answer'] == '2'


def test_model_failure_is_visible_and_retryable(
    db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 'codex', 'planning')
    build(db)
    models.inkling.fail_from = 1
    assert main(['decisions', 'extract', '--through', THROUGH]) != 0
    captured = capsys.readouterr()
    assert 'model errors 1' in captured.out
    assert BODY_MARKER not in captured.out + captured.err
    assert found(db) == []
    models.inkling.fail_from = None
    models.prediction.errors['POST'] = (500, BODY_MARKER.encode())
    assert main(['decisions', 'extract', '--through', THROUGH]) != 0
    captured = capsys.readouterr()
    assert 'model errors 1' in captured.out
    assert BODY_MARKER not in captured.out + captured.err
    models.prediction.errors.clear()
    assert 'model errors 0' in extract(capsys)
    [case] = found(db)
    assert inspect(case, capsys)['probabilities']['choice']['choice'] == '1'


def test_review_requires_evidence_for_target_and_explicit_sharing(
    db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]
) -> None:
    evidence = seed(db, 'codex', 'planning')
    seed(db, 'codex', 'recommendation', reply='yes')
    build(db)
    extract(capsys)
    by_kind = {inspect(id_, capsys)['evidence']['category']: id_ for id_ in found(db)}
    planning, recommendation = by_kind['planning'], by_kind['recommendation']
    assert inspect(planning, capsys)['review'] is None
    assert evidence is not None
    assert main(['decisions', 'label', str(planning), '--answer', '1', '--general', '--reply', evidence]) == 0
    capsys.readouterr()
    review = inspect(planning, capsys)['review']
    assert review['answer'] == '1'
    assert review['shareable'] is True
    assert review['verified_reply_id'] == evidence
    assert main(['decisions', 'label', str(recommendation), '--answer', '1', '--reply', evidence]) != 0
    capsys.readouterr()
    assert main(['decisions', 'label', str(recommendation), '--answer', '1']) == 0
    capsys.readouterr()
    review = inspect(recommendation, capsys)['review']
    assert review['answer'] == '1'
    assert review['shareable'] is False
    assert review['verified_reply_id'] is None


def test_walkthrough(db: psycopg.Connection, models: Models, capsys: pytest.CaptureFixture[str]) -> None:
    seed(db, 'claude', 'planning')
    seed(db, 'pi', 'review', reply='I edited the retries module.')
    build(db)
    dry = extract(capsys, '--dry-run')
    assert found(db) == []
    assert 'new cases 2' in dry
    print(dry.strip())
    applied = extract(capsys)
    assert 'explicit 1' in applied and 'hypotheses 1' in applied
    print(applied.strip())
    replay = extract(capsys)
    assert 'new cases 0' in replay
    print(replay.strip())
