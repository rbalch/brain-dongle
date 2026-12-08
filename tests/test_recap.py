import itertools
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest

from brain_dongle import cli, recap, reflect
from tests.conftest import CliEnv
from tests.fakeslack import FakeSlack
from tests.test_alert import episode
from tests.test_dream import seed_many
from tests.test_lessons import mk_lesson, refl

MODEL = 'fake-llm'
LLM = f'llm_url = "http://llm.invalid/v1/"\nllm_model = "{MODEL}"\n'
CHANNEL = 'CFAKE00001'
_tags = itertools.count()


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    f = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    yield f
    f.close()


@pytest.fixture(autouse=True)
def config(cli_env: CliEnv) -> CliEnv:
    secrets = cli_env.root / 'secrets.toml'
    secrets.write_text('slack_bot_token = "xoxb-synthetic"\n')
    cli_env.config.write_text(f'secrets_file = "{secrets}"\nslack_channel = "{CHANNEL}"\n' + LLM)
    return cli_env


def mk_run(
    db: psycopg.Connection,
    *,
    status: str = 'ok',
    started_h: float = 2,
    reflected: int = 10,
    corrections: int = 1,
    error: str | None = None,
) -> int:
    now = datetime.now(UTC)
    row = db.execute(
        'insert into dream_runs (started_at, finished_at, status, model, prompt_version, reflected, corrections, error)'
        ' values (%s, %s, %s, %s, %s, %s, %s, %s) returning id',
        (
            now - timedelta(hours=started_h),
            now - timedelta(hours=started_h - 1),
            status,
            MODEL,
            reflect.PROMPT_VERSION,
            reflected,
            corrections,
            error,
        ),
    ).fetchone()
    assert row is not None
    return row[0]


def event(db: psycopg.Connection, lesson: int, action: str, detail: str | None = None) -> None:
    db.execute('insert into lesson_events (lesson_id, action, detail) values (%s, %s, %s)', (lesson, action, detail))


def support(db: psycopg.Connection, lesson: int, n: int) -> None:
    for _ in range(n):
        episode(db, f'r{next(_tags)}', 1)
        db.execute(
            'insert into lesson_evidence (lesson_id, episode_id, stance)'
            " select %s, id, 'support' from episodes order by id desc limit 1",
            (lesson,),
        )


def recapped(db: psycopg.Connection, run_id: int) -> Any:
    row = db.execute('select recapped_at from dream_runs where id = %s', (run_id,)).fetchone()
    assert row is not None
    return row[0]


def out(capsys: pytest.CaptureFixture[str]) -> list[str]:
    return capsys.readouterr().out.splitlines()


def test_dry_run_prints_and_leaves_recapped_null(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    run = mk_run(db)
    old = mk_lesson(db, 'Prefer an index to a cache.')
    new = mk_lesson(db, 'Run the tests first.')
    event(db, new, 'new')
    for _ in range(3):
        event(db, old, 'reinforce')
    support(db, old, 4)
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys) == [
        'dream: reflected 10, 1 corrections',
        f'new live behavior [global] #{new}: Run the tests first.',
        f'reinforced #{old} (4 episodes): Prefer an index to a cache.',
        'repeat corrections 7d: 0/0',
    ]
    assert recapped(db, run) is None


def test_post_sets_recapped_and_second_run_is_silent(
    db: psycopg.Connection, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    run = mk_run(db)
    lesson = mk_lesson(db, 'Run the tests first.')
    event(db, lesson, 'new')
    assert cli.main(['recap']) == 0
    assert len(fake.calls) == 1
    method, fields, _ = fake.calls[0]
    assert method == 'chat.postMessage'
    assert fields['text'].startswith('braindongle\n')
    assert recapped(db, run) is not None
    capsys.readouterr()
    assert cli.main(['recap']) == 0
    assert capsys.readouterr().out == ''
    assert len(fake.calls) == 1


def test_run_with_no_events_posts_nothing_and_is_consumed(
    db: psycopg.Connection, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    run = mk_run(db)
    assert cli.main(['recap']) == 0
    assert capsys.readouterr().out == ''
    assert fake.calls == []
    assert recapped(db, run) is not None


def test_no_runs_prints_nothing(db: psycopg.Connection, fake: FakeSlack, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['recap']) == 0
    assert capsys.readouterr().out == ''
    assert fake.calls == []


def test_kill_after_the_run_started_is_included(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    lesson = mk_lesson(db, 'Never cache it.', status='killed')
    event(db, lesson, 'kill')
    assert cli.main(['recap', '--dry-run']) == 0
    assert f'killed #{lesson}: Never cache it.' in out(capsys)


def test_events_before_the_run_are_excluded(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    lesson = mk_lesson(db, 'Old news.')
    event(db, lesson, 'new')
    db.execute("update lesson_events set at = now() - interval '5 hours'")
    mk_run(db, started_h=2)
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys) == []


def test_more_than_thirty_lessons_are_capped(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    for i in range(35):
        event(db, mk_lesson(db, f'Rule {i}.'), 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    lines = out(capsys)
    assert len([ln for ln in lines if ln.startswith('new ')]) == 30
    assert '… and 5 more (bdongle lessons list)' in lines
    assert lines[0].startswith('dream:')
    assert lines[-1].startswith('repeat corrections 7d:')


def test_every_action_in_order(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    killed = mk_lesson(db, 'K rule.', status='killed')
    edited = mk_lesson(db, 'E rule.', edited=True)
    old = mk_lesson(db, 'Old rule.', status='replaced')
    newer = mk_lesson(db, 'Newer rule.')
    db.execute('update lessons set supersedes_id = %s where id = %s', (old, newer))
    narrowed = mk_lesson(db, 'N rule.', scope=('repo', 'demo'))
    reinforced = mk_lesson(db, 'R rule.')
    promoted = mk_lesson(db, 'P rule.')
    fresh = mk_lesson(db, 'F rule.', status='candidate')
    event(db, killed, 'kill')
    event(db, edited, 'edit')
    event(db, old, 'replace')
    event(db, newer, 'new')
    event(db, narrowed, 'narrow', 'repo:demo')
    event(db, reinforced, 'reinforce')
    event(db, promoted, 'promote')
    event(db, fresh, 'new')
    support(db, reinforced, 2)
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys)[1:-1] == [
        f'new candidate behavior [global] #{fresh}: F rule.',
        f'live now #{promoted}: P rule.',
        f'reinforced #{reinforced} (2 episodes): R rule.',
        f'narrowed #{narrowed} to repo:demo: N rule.',
        f'replaced #{old} by #{newer}: Newer rule.',
        f'edited #{edited}: E rule.',
        f'killed #{killed}: K rule.',
    ]


def test_stopped_and_failed_runs(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db, status='stopped')
    event(db, mk_lesson(db, 'A.'), 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys)[0] == 'dream: reflected 10, 1 corrections, stopped at the window'
    db.execute('delete from dream_runs')
    mk_run(db, status='failed', error='HTTP 500')
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys)[0] == 'dream: reflected 10, 1 corrections, failed: HTTP 500'


def test_two_unrecapped_runs_make_one_recap(
    db: psycopg.Connection, fake: FakeSlack, capsys: pytest.CaptureFixture[str]
) -> None:
    older = mk_run(db, started_h=30, reflected=5)
    newer = mk_run(db, started_h=2, reflected=7)
    a = mk_lesson(db, 'First.')
    b = mk_lesson(db, 'Second.')
    event(db, a, 'new')
    db.execute("update lesson_events set at = now() - interval '25 hours'")
    event(db, b, 'new')
    assert cli.main(['recap']) == 0
    lines = out(capsys)
    assert lines[0] == 'dream: reflected 7, 1 corrections'
    assert any(f'#{a}:' in ln for ln in lines) and any(f'#{b}:' in ln for ln in lines)
    assert len(fake.calls) == 1
    assert recapped(db, older) is not None and recapped(db, newer) is not None


def test_untrusted_text_is_cleaned(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    lesson = mk_lesson(db, '\x1b[31mred rule\nsecond line', scope=('repo', '\x1b[31mdemo\nhidden'))
    event(db, lesson, 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    lines = out(capsys)
    assert len(lines) == 3
    assert 'second line' not in lines[1] and 'hidden' not in lines[1]
    assert '\x1b' not in ''.join(lines)
    assert lines[1].startswith(f'new live behavior [repo:[31mdemo] #{lesson}: ')


def test_replace_night(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    old = mk_lesson(db, 'Old.', status='replaced')
    new = mk_lesson(db, 'New.')
    db.execute('update lessons set supersedes_id = %s where id = %s', (old, new))
    event(db, old, 'replace')
    event(db, new, 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    lines = out(capsys)
    assert f'replaced #{old} by #{new}: New.' in lines
    assert not any(ln.startswith('new ') for ln in lines)


def test_narrow_night_prints_the_lessons_scope(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    old = mk_lesson(db, 'Broad.', scope=('repo', 'demo'))
    new = mk_lesson(db, 'Specific.', status='candidate')
    event(db, old, 'narrow', 'scope unchanged')
    event(db, old, 'narrow', 'scope unchanged')
    event(db, new, 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    lines = out(capsys)
    assert f'new candidate behavior [global] #{new}: Specific.' in lines
    assert [ln for ln in lines if ln.startswith('narrowed')] == [f'narrowed #{old} to repo:demo: Broad.']


def test_lines_function_returns_run_ids(db: psycopg.Connection) -> None:
    assert recap.lines(db, MODEL, datetime.now(UTC)) == ([], [])
    run = mk_run(db)
    assert recap.lines(db, MODEL, datetime.now(UTC)) == ([run], [])


def test_delivery_failure_keeps_recapped_null(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    f = FakeSlack(error='not_in_channel')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    try:
        run = mk_run(db)
        event(db, mk_lesson(db, 'A.'), 'new')
        assert cli.main(['recap']) == 1
        assert 'not delivered' in capsys.readouterr().err
        assert recapped(db, run) is None
    finally:
        f.close()


def test_needs_llm_model(config: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    config.config.write_text('')
    assert cli.main(['recap']) == 1
    assert capsys.readouterr().err.strip() == 'bdongle recap: llm_model is not configured'


def test_failed_error_is_cleaned(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db, status='failed', error='\x1b[31mHTTP 500\nsecond line')
    event(db, mk_lesson(db, 'A.'), 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    first = out(capsys)[0]
    assert first == 'dream: reflected 10, 1 corrections, failed: [31mHTTP 500'


def test_reinforced_counts_support_only(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    lesson = mk_lesson(db, 'R rule.')
    event(db, lesson, 'reinforce')
    support(db, lesson, 2)
    episode(db, 'contra', 1)
    db.execute(
        'insert into lesson_evidence (lesson_id, episode_id, stance)'
        " select %s, id, 'contradict' from episodes order by id desc limit 1",
        (lesson,),
    )
    assert cli.main(['recap', '--dry-run']) == 0
    assert f'reinforced #{lesson} (2 episodes): R rule.' in out(capsys)


def test_repeat_line_uses_a_seven_day_window(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    event(db, mk_lesson(db, 'R rule.'), 'edit')
    first, second, third = seed_many(db, 3)
    for ep, days in ((first, 30), (second, 10), (third, 3)):
        reflect.save(db, refl(ep))
        db.execute('update episodes set started_at = now() - make_interval(days => %s) where id = %s', (days, ep))
        db.execute("insert into lesson_evidence (lesson_id, episode_id, stance) values (1, %s, 'support')", (ep,))
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys)[-1] == 'repeat corrections 7d: 1/1'


def test_rescope_events_are_ignored(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    fresh = mk_lesson(db, 'F rule.', status='candidate')
    event(db, fresh, 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    plain = out(capsys)
    other = mk_lesson(db, 'O rule.', scope=('repo', 'demo'))
    event(db, other, 'rescope', 'repo:~/code/demo → repo:demo')
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys) == plain


def test_an_unknown_event_action_still_raises_in_the_recap(fresh_db: psycopg.Connection) -> None:
    fresh_db.execute('alter table lesson_events drop constraint lesson_events_action_check')
    mk_run(fresh_db)
    event(fresh_db, mk_lesson(fresh_db, 'R'), 'bogus')
    with pytest.raises(KeyError):
        recap.lines(fresh_db, MODEL, datetime.now(UTC))


def test_demote_events_are_ignored(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    mk_run(db)
    fresh = mk_lesson(db, 'F rule.', status='candidate')
    event(db, fresh, 'new')
    assert cli.main(['recap', '--dry-run']) == 0
    plain = out(capsys)
    other = mk_lesson(db, 'O rule.', scope=('repo', 'demo'), status='candidate')
    event(db, other, 'demote', '1 session, 1 day')
    assert cli.main(['recap', '--dry-run']) == 0
    assert out(capsys) == plain
