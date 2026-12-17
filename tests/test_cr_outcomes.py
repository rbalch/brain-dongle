"""Acceptance checks for advisory served-lesson outcomes, using synthetic records."""

import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest

from brain_dongle import cli, episodes, prime, systemone
from tests.conftest import CliEnv, schema_url
from tests.episode_fixtures import mk_session, mk_turn
from tests.test_lessons import mk_lesson

NOW = datetime.now(UTC)


def seed(db: psycopg.Connection, sid: str, *, host: str = 'hostA', source: str = 'claude') -> int:
    session = mk_session(db, sid, cwd='/tmp/x', host=host, source=source)
    mk_turn(db, session, 0, 'user', 'Add the index')
    mk_turn(db, session, 1, 'assistant', 'Added index')
    episodes.build(db)
    row = db.execute('select id from episodes where session_id = %s', (session,)).fetchone()
    assert row is not None
    db.execute(
        'update episodes set started_at = %s, ended_at = %s where id = %s',
        (NOW - timedelta(hours=26), NOW - timedelta(hours=25), row[0]),
    )
    return row[0]


def delivery(
    db: psycopg.Connection,
    sid: str,
    *,
    host: str = 'hostA',
    tool: str = 'claude',
    via: str = 'prime',
    lesson: int | None = None,
    scope: tuple[str, str | None] = ('global', None),
) -> int:
    lid = lesson or mk_lesson(db, 'Use an index.', scope=scope)
    served = prime.Served(lid, 'behavior', 'Use an index.', *scope, 0)
    serve = prime.log(
        db, tool=tool, via=via, where=prime.Place('/tmp/x', 'x', ()), served=[served], session_id=sid, host=host
    )
    db.execute('update serves set at = %s where id = %s', (NOW - timedelta(hours=27), serve))
    return serve


class Fake:
    def __init__(self, answers: list[str]):
        self.answers = iter(answers)
        self.calls: list[object] = []

    def ask(self, state: object, questions: dict) -> dict:
        self.calls.append(state)
        choice = next(self.answers)
        return {
            name: {'choice': next(iter(q['criteria'])) if name == 'evidence' else choice}
            for name, q in questions.items()
        }


def command(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(['decisions', 'outcomes', '--days', '30', *args])
    result = capsys.readouterr()
    return code, result.out


def configure(cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, fake: Fake) -> None:
    cli_env.config.write_text('decision_url = "http://localhost:12345"\ndecision_model = "synthetic"\n')
    monkeypatch.setattr(systemone, 'SystemOneClient', lambda *a, **kw: fake)


def test_walkthrough(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for sid in ('followed', 'missed'):
        seed(db, sid)
        delivery(db, sid)
    delivery(db, 'unmatched')
    fake = Fake(['applicable', 'followed', 'applicable', 'missed'])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    for _ in range(2):
        code, _ = command(capsys, '--refresh')
        assert code == 0
    code, out = command(capsys, '--json')
    assert code == 0
    report = json.loads(out)
    assert report['opportunities'] == 2
    assert report['outcomes']['followed'] == 1
    assert report['outcomes']['missed'] == 1
    assert report['unknown'] == 1
    print('followed 1, missed 1, unknown 1')


@pytest.mark.parametrize('outcome', ['followed', 'missed', 'corrected', 'overridden', 'unknown'])
def test_outcomes(
    db: psycopg.Connection,
    cli_env: CliEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    outcome: str,
) -> None:
    seed(db, 's')
    delivery(db, 's')
    configure(cli_env, monkeypatch, Fake(['applicable', outcome]))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['opportunities'] == 1
    assert report['outcomes'][outcome] == 1


def test_no_opportunity(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')
    configure(cli_env, monkeypatch, Fake(['no_opportunity']))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['no_opportunity'] == 1
    assert report['opportunities'] == 0


@pytest.mark.parametrize('mismatch', ['earlier', 'host', 'session', 'source', 'mcp', 'no_reply'])
def test_unmatched_evidence_is_unknown(
    db: psycopg.Connection,
    cli_env: CliEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mismatch: str,
) -> None:
    eid = seed(db, 's')
    delivery(
        db,
        'other' if mismatch == 'session' else 's',
        host='other' if mismatch == 'host' else 'hostA',
        tool='codex' if mismatch == 'source' else 'mcp' if mismatch == 'mcp' else 'claude',
        via='mcp' if mismatch == 'mcp' else 'prime',
    )
    if mismatch == 'earlier':
        db.execute('update episodes set started_at = %s where id = %s', (NOW - timedelta(hours=28), eid))
    if mismatch == 'no_reply':
        db.execute('update episodes set final_text = null where id = %s', (eid,))
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['unknown'] == 1
    assert report['opportunities'] == 0
    assert fake.calls == []


def test_repeat_snapshot_and_read_only(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    lesson = mk_lesson(db, 'Use an index.')
    db.commit()
    assert cli.main(['prime', '--cwd', '/tmp/x', '--tool', 'claude', '--session', 's', '--host', 'hostA']) == 0
    out = capsys.readouterr().out
    assert (
        out
        == f"Ryan's lessons for x (from braindongle; cite #id when one shapes your answer):\n- #{lesson} [global] Use an index.\n"
    )
    row = db.execute('update serves set at = %s returning id', (NOW - timedelta(hours=27),)).fetchone()
    assert row is not None
    serve = row[0]
    delivery(db, 's', lesson=lesson)
    db.execute("update lessons set rule = 'Use a scan.' where id = %s", (lesson,))
    fake = Fake(['applicable', 'followed'])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    first = db.execute('select count(*) from lesson_outcomes').fetchone()
    assert command(capsys, '--refresh')[0] == 0
    assert db.execute('select count(*) from lesson_outcomes').fetchone() == first == (1,)
    assert len(fake.calls) == 2
    assert 'Use an index.' in str(fake.calls[0])
    assert 'Use a scan.' not in str(fake.calls[0])
    assert command(capsys, '--json')[0] == 0
    assert len(fake.calls) == 2
    assert db.execute('select status from lessons where id = %s', (lesson,)).fetchone() == ('live',)
    assert db.execute('select count(*) from serve_lessons where serve_id = %s', (serve,)).fetchone() == (1,)


def test_timeout_is_unknown(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')
    fake = Fake([])

    def fail(*args: object, **kwargs: object) -> dict:
        raise systemone.SystemOneError('timeout')

    monkeypatch.setattr(fake, 'ask', fail)
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1


def test_old_serve_without_snapshot_is_unknown(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    lesson = mk_lesson(db, 'Use an index.')
    serve = db.execute(
        'insert into serves (tool, via, source_session_id, host, cwd, at) values '
        "( 'claude', 'prime', 's', 'hostA', '/tmp/x', %s) returning id",
        (NOW - timedelta(hours=27),),
    ).fetchone()
    assert serve is not None
    db.execute('insert into serve_lessons (serve_id, lesson_id, position) values (%s, %s, 1)', (serve[0], lesson))
    db.execute("update lessons set rule = 'Use a scan.' where id = %s", (lesson,))
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1
    assert fake.calls == []


def test_invalid_evidence_is_unknown(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')

    class BadEvidence(Fake):
        def ask(self, state: object, questions: dict) -> dict:
            answer = super().ask(state, questions)
            if 'evidence' in answer:
                answer['evidence']['choice'] = '999999999'
            return answer

    configure(cli_env, monkeypatch, BadEvidence(['applicable', 'followed']))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['unknown'] == 1
    assert report['outcomes']['followed'] == 0


def test_missing_session_id_is_unknown(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    serve = delivery(db, 's')
    db.execute('update serves set source_session_id = null where id = %s', (serve,))
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1
    assert fake.calls == []


def test_show_outcome(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    episode = seed(db, 's')
    serve = delivery(db, 's')
    fake = Fake(['applicable', 'missed'])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    [case_id] = report['case_ids']
    assert cli.main(['decisions', 'show', case_id, '--json']) == 0
    case = json.loads(capsys.readouterr().out)
    assert case['serve_id'] == serve
    assert case['episode_id'] == episode
    assert case['lesson_snapshot']['rule'] == 'Use an index.'
    assert case['supporting_episode_ids'] == [episode]
    assert case['applicability'] == 'applicable'
    assert case['outcome'] == 'missed'
    assert len(fake.calls) == 2


def test_outcome_timeout_preserves_applicability(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')

    class OutcomeTimeout(Fake):
        def ask(self, state: object, questions: dict) -> dict:
            if 'outcome' in questions:
                raise systemone.SystemOneError('timeout')
            return super().ask(state, questions)

    configure(cli_env, monkeypatch, OutcomeTimeout(['applicable']))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['opportunities'] == report['outcomes']['unknown'] == 1
    assert report['unknown'] == 0


def test_pending_episode_settles(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    episode = seed(db, 's')
    delivery(db, 's')
    db.execute('update episodes set ended_at = now() where id = %s', (episode,))
    fake = Fake(['applicable', 'followed'])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1
    assert fake.calls == []
    db.execute("update episodes set ended_at = now() - interval '25 hours' where id = %s", (episode,))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['unknown'] == 0
    assert report['opportunities'] == report['outcomes']['followed'] == 1


def test_ambiguous_session_match(
    fresh_db: psycopg.Connection,
    fresh_schema: str,
    cli_env: CliEnv,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # The current ingest schema rejects duplicates. Simulate a store with two plausible session rows.
    fresh_db.execute('alter table sessions drop constraint sessions_source_source_session_id_key')
    seed(fresh_db, 's')
    mk_session(fresh_db, 's', cwd='/tmp/x')
    delivery(fresh_db, 's')
    monkeypatch.setenv('BDONGLE_DATABASE_URL', schema_url(fresh_schema))
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    fresh_db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['unknown'] == 1
    assert report['opportunities'] == 0
    assert fake.calls == []


def test_scoped_delivery_conflicts_with_session_project(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's', scope=('repo', 'x'))
    db.execute("update sessions set cwd = '/tmp/other-client' where source_session_id = 's'")
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1
    assert fake.calls == []


def test_episode_with_foreign_turn_provenance_is_unknown(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')
    db.execute("update file_versions set host = 'other-client'")
    fake = Fake([])
    configure(cli_env, monkeypatch, fake)
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    assert json.loads(command(capsys, '--json')[1])['unknown'] == 1
    assert fake.calls == []


def test_model_can_decline_to_cite_evidence(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, 's')
    delivery(db, 's')

    class NoEvidence(Fake):
        def ask(self, state: object, questions: dict) -> dict:
            answer = super().ask(state, questions)
            if 'outcome' in questions:
                assert 'none' in questions['evidence']['criteria']
                answer['evidence']['choice'] = 'none'
            return answer

    configure(cli_env, monkeypatch, NoEvidence(['applicable', 'followed']))
    db.commit()
    assert command(capsys, '--refresh')[0] == 0
    report = json.loads(command(capsys, '--json')[1])
    assert report['opportunities'] == report['outcomes']['unknown'] == 1
    assert report['outcomes']['followed'] == 0
