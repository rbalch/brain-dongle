import json
from datetime import UTC, datetime

import psycopg
import pytest

from brain_dongle import cli, config, reflect
from brain_dongle.commands import status as status_cmd
from tests.conftest import CliEnv
from tests.test_land import ingest, write

SHIP = {'host': 'hostA', 'shipped_at': '2026-12-03T01:00:00Z', 'shipper_version': '0.1.0', 'sources': {}}


def status(capsys: pytest.CaptureFixture[str]) -> str:
    capsys.readouterr()
    assert cli.main(['status']) == 0
    return capsys.readouterr().out


def run(db: psycopg.Connection, day: str, state: str = 'ok', errors: int = 0) -> None:
    db.execute(
        'insert into ingest_runs (started_at, status, parse_errors) values (%s, %s, %s)',
        (datetime.fromisoformat(f'{day}T03:00:00+00:00'), state, errors),
    )


def alert(db: psycopg.Connection, day: str) -> None:
    db.execute(
        "insert into alerts (sent_at, kind, message, delivered) values (%s, 'x', 'm', true)",
        (datetime.fromisoformat(f'{day}T12:00:00+00:00'),),
    )


def test_status_rows_and_footer(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    cli_env.config.write_text('[hosts.laptop]\nmax_silent_nights = 3\n')
    write(cli_env, 'hostA/claude/p/s1.jsonl', '{"x":1}\n')
    write(cli_env, 'hostA/claude/p/s2.jsonl', '{"x":2}\n')
    write(cli_env, 'hostA/atuin/records.db', 'db')
    write(cli_env, 'hostA/_ship.json', json.dumps(SHIP))
    assert ingest(cli_env) == 0
    out = status(capsys).splitlines()
    assert out[0] == 'hostA  last pull 2026-12-03 01:00'
    assert out[1] == '  atuin: files 1, commands 0'
    assert out[2] == '  claude: files 2, sessions 0'
    assert out[3] == 'laptop  last pull never'
    footer = [line for line in out if line.startswith('last ingest')]
    assert len(footer) == 1
    assert footer[0].endswith(' ok, 0 parse errors')
    assert footer[0].startswith(f'last ingest {datetime.now(UTC):%Y-%m-%d} ')
    assert out[-4].startswith('quiet nights in a row: ')
    assert out[-3] == 'episodes 0 (0 corrected), embedded 0'


def test_status_empty_db(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    out = status(capsys)
    assert 'last ingest never' in out
    assert 'quiet nights in a row: 0' in out


def test_quiet_nights_three_in_a_row(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    for day in ('2026-11-01', '2026-11-02', '2026-11-03'):
        run(db, day)
    assert 'quiet nights in a row: 3' in status(capsys)


def test_quiet_nights_alert_on_middle_day(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    for day in ('2026-11-01', '2026-11-02', '2026-11-03'):
        run(db, day)
    alert(db, '2026-11-02')
    assert 'quiet nights in a row: 1' in status(capsys)


def test_quiet_nights_gap_breaks_streak(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    run(db, '2026-11-01')
    run(db, '2026-11-03')
    assert 'quiet nights in a row: 1' in status(capsys)


def test_quiet_nights_errors_and_running_break(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    run(db, '2026-11-01')
    run(db, '2026-11-02', errors=1)
    run(db, '2026-11-03')
    assert 'quiet nights in a row: 1' in status(capsys)
    run(db, '2026-11-04', state='running')
    assert 'quiet nights in a row: 0' in status(capsys)


def attempt(db: psycopg.Connection, host: str, status: str, error: str | None = None, hour: int = 2) -> None:
    db.execute(
        'insert into pull_attempts (host, started_at, status, error) values (%s, %s, %s, %s)',
        (host, datetime.fromisoformat(f'2026-12-03T{hour:02d}:30:00+00:00'), status, error),
    )


def host_lines(out: str, host: str) -> list[str]:
    """The host line plus the attempt line directly under it, if any."""
    all_lines = out.splitlines()
    i = next(i for i, line in enumerate(all_lines) if line.startswith(f'{host}  last pull'))
    return [all_lines[i], *[x for x in all_lines[i + 1 : i + 2] if x.startswith('  last attempt')]]


def test_status_ok_attempt_has_no_attempt_line(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    write(cli_env, 'hostA/_ship.json', json.dumps(SHIP))
    assert ingest(cli_env) == 0
    attempt(db, 'hostA', 'ok')
    assert host_lines(status(capsys), 'hostA') == ['hostA  last pull 2026-12-03 01:00']
    assert 'last attempt' not in status(capsys)


def test_status_unreachable_attempt_line(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text('[hosts.cortex]\nmax_silent_nights = 1\n')
    err = 'ssh: connect to host cortex port 22: Connection timed out'
    attempt(db, 'cortex', 'unreachable', err)
    assert host_lines(status(capsys), 'cortex') == [
        'cortex  last pull never',
        f'  last attempt 2026-12-03 02:30 unreachable: {err}',
    ]


def test_status_running_attempt_no_error(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    attempt(db, 'cortex', 'running')
    assert '  last attempt 2026-12-03 02:30 running\n' in status(capsys)


def test_status_error_cleaned(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    attempt(db, 'cortex', 'failed', 'first\x1b[31m line\nsecond line')
    out = status(capsys)
    assert '  last attempt 2026-12-03 02:30 failed: first[31m line\n' in out
    assert 'second' not in out
    assert '\x1b' not in out


def test_status_whitespace_or_null_error_has_no_colon(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    attempt(db, 'cortex', 'failed', '  \n ')
    attempt(db, 'laptop', 'failed', None)
    out = status(capsys)
    assert '  last attempt 2026-12-03 02:30 failed\n' in out
    assert out.count('2026-12-03 02:30 failed\n') == 2
    assert 'None' not in out


def test_status_configured_host_with_nothing(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text('[hosts.laptop]\nmax_silent_nights = 3\n')
    out = status(capsys)
    assert host_lines(out, 'laptop') == ['laptop  last pull never']
    assert 'last attempt' not in out


def test_status_host_only_in_pull_attempts_listed(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    attempt(db, 'ghost', 'failed', 'boom')
    assert host_lines(status(capsys), 'ghost') == [
        'ghost  last pull never',
        '  last attempt 2026-12-03 02:30 failed: boom',
    ]


def test_status_newest_attempt_by_id_not_time(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    attempt(db, 'cortex', 'ok', hour=9)  # lower id, later time
    attempt(db, 'cortex', 'failed', 'boom', hour=1)  # higher id wins
    assert '  last attempt 2026-12-03 01:30 failed: boom\n' in status(capsys)
    attempt(db, 'cortex', 'ok', hour=0)
    assert 'last attempt' not in status(capsys)


def test_status_attempt_time_is_utc_whatever_the_session_zone(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv('PGTZ', 'America/New_York')  # the CLI connects after this, so its session is New York
    attempt(db, 'cortex', 'failed', 'boom', hour=2)  # 02:30 UTC is 21:30 the evening before in New York
    assert '  last attempt 2026-12-03 02:30 failed: boom\n' in status(capsys)


def test_render_matches_run_output(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    cli_env.config.write_text('[hosts.laptop]\nmax_silent_nights = 3\n')
    write(cli_env, 'hostA/claude/p/s1.jsonl', '{"x":1}\n')
    write(cli_env, 'hostA/_ship.json', json.dumps(SHIP))
    assert ingest(cli_env) == 0
    printed = status(capsys).splitlines()
    assert status_cmd.render(db, config.load()) == printed


def test_status_episodes_line_is_last(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import episodes
    from tests.episode_fixtures import corrections_case

    assert status(capsys).splitlines()[-3] == 'episodes 0 (0 corrected), embedded 0'
    corrections_case(db)
    episodes.build(db)
    out = status(capsys).splitlines()
    assert out[-3] == 'episodes 2 (2 corrected), embedded 0'
    assert out[-4].startswith('quiet nights in a row: ')


def test_status_embedded_counts_episodes_with_a_row_for_the_model(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from brain_dongle import embed, episodes
    from tests.episode_fixtures import corrections_case
    from tests.fakeembed import FakeEmbed

    corrections_case(db)
    episodes.build(db)
    server = FakeEmbed().start()
    try:
        cli_env.config.write_text(f'embed_url = "{server.url}"\nembed_model = "fake-embed"\n')
        assert status(capsys).splitlines()[-3] == 'episodes 2 (2 corrected), embedded 0'
        result = embed.run(db, embed.Embedder(server.url, 'fake-embed'), 'fake-embed')
        assert result.embedded == 2
        assert status(capsys).splitlines()[-3] == 'episodes 2 (2 corrected), embedded 2'
        cli_env.config.write_text(f'embed_url = "{server.url}"\nembed_model = "other-model"\n')
        assert status(capsys).splitlines()[-3] == 'episodes 2 (2 corrected), embedded 0'
    finally:
        server.stop()


def _seed_dream(db: psycopg.Connection) -> tuple[int, int]:
    from brain_dongle import reflect
    from tests.test_lessons import mk_lesson, refl
    from tests.test_reflect import seed

    a = seed(db, ['ask one'], sid='st-a')[0]
    b = seed(db, ['ask two'], sid='st-b')[0]
    db.execute("update episodes set started_at = now() - interval '1 day' where id = %s", (a,))
    db.execute("update episodes set started_at = now() - interval '2 hours' where id = %s", (b,))
    reflect.save(db, refl(a))
    lesson = mk_lesson(db, 'Prefer an index to a cache.')
    mk_lesson(db, 'candidate rule', status='candidate')
    mk_lesson(db, 'dead rule', status='killed')
    mk_lesson(db, 'old rule', status='replaced')
    for episode in (a, b):
        db.execute(
            "insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, 'support')", (lesson, episode)
        )
    reflect.save(db, refl(b))
    db.execute("update episodes set ended_at = now() - interval '2 hours' where id in (%s, %s)", (a, b))
    return a, b


def test_status_dream_lines_with_a_model(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_reflect import MODEL

    _seed_dream(db)
    cli_env.config.write_text(f'llm_url = "http://127.0.0.1:1/v1/"\nllm_model = "{MODEL}"\n')
    db.execute(
        "insert into dream_runs (started_at, status, model, prompt_version) values ('2026-12-02T04:30:00Z', 'ok', %s, %s)",
        (MODEL, reflect.PROMPT_VERSION),
    )
    out = status(capsys).splitlines()
    assert out[-4] == 'episodes 2 (0 corrected), embedded 0'
    assert out[-3] == f'reflected 2 of 2 ({MODEL} {reflect.PROMPT_VERSION}), last dream 2026-12-02 04:30 ok'
    assert out[-2] == 'lessons 1 live, 1 candidate, 1 killed; repeat corrections 7d 1/2'


def test_status_dream_never_ran(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from tests.test_reflect import MODEL

    cli_env.config.write_text(f'llm_url = "http://127.0.0.1:1/v1/"\nllm_model = "{MODEL}"\n')
    out = status(capsys).splitlines()
    assert out[-3] == f'reflected 0 of 0 ({MODEL} {reflect.PROMPT_VERSION}), last dream never'
    assert out[-2] == 'lessons 0 live, 0 candidate, 0 killed; repeat corrections 7d 0/0'


def test_status_without_a_model_has_only_the_lessons_line(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed_dream(db)
    out = status(capsys).splitlines()
    assert out[-2] == 'lessons 1 live, 1 candidate, 1 killed; repeat corrections 7d -'
    assert out[-3] == 'episodes 2 (0 corrected), embedded 0'
    assert not any(line.startswith('reflected ') for line in out)


def _fail(
    db: psycopg.Connection, episode: int, attempts: int, model: str = 'fake-llm', version: str = reflect.PROMPT_VERSION
) -> None:
    db.execute(
        'insert into reflect_failures (episode_id, model, prompt_version, attempts, last_error)'
        " values (%s, %s, %s, %s, 'bad response: cut off')",
        (episode, model, version, attempts),
    )


def test_status_shows_skipped_at_two_attempts(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_reflect import MODEL, seed

    _a, b = _seed_dream(db)
    (a,) = seed(db, ['ask three'], sid='st-c')  # never reflected
    cli_env.config.write_text(f'llm_url = "http://127.0.0.1:1/v1/"\nllm_model = "{MODEL}"\n')
    assert 'skipped' not in status(capsys)
    _fail(db, a, 1)
    assert 'skipped' not in status(capsys)
    db.execute('update reflect_failures set attempts = 2')
    _fail(db, b, 5, model='other-model')
    _fail(db, b, 5, version='r0')
    out = status(capsys).splitlines()
    assert out[-3] == f'reflected 2 of 2 ({MODEL} {reflect.PROMPT_VERSION}), last dream never, skipped 1'


def test_status_does_not_count_a_reflected_episode_as_skipped(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from tests.test_lessons import refl
    from tests.test_reflect import MODEL, seed

    a, _b = _seed_dream(db)
    (c,) = seed(db, ['ask three'], sid='st-c')  # no reflection, failed twice: skipped
    (d,) = seed(db, ['ask four'], sid='st-d')  # a correction with no support row, failed twice after: skipped
    from brain_dongle import reflect

    reflect.save(db, refl(d, 'Rule D'))
    cli_env.config.write_text(f'llm_url = "http://127.0.0.1:1/v1/"\nllm_model = "{MODEL}"\n')
    _fail(db, a, 2)  # reflected and applied: never skipped, whatever its failure row says
    _fail(db, c, 2)
    _fail(db, d, 2)
    db.execute("update reflect_failures set last_failed_at = now() + interval '1 hour' where episode_id = %s", (d,))
    assert status(capsys).splitlines()[-3].endswith(', skipped 2')
    # a failure older than the reflection that followed it no longer hides it
    db.execute("update reflect_failures set last_failed_at = now() - interval '1 hour' where episode_id = %s", (d,))
    assert status(capsys).splitlines()[-3].endswith(', skipped 1')


def test_status_served_24h_line(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from brain_dongle import prime
    from tests.test_lessons import mk_lesson

    assert status(capsys).splitlines()[-1] == 'served 24h: 0 sessions, 0 lessons'
    a = mk_lesson(db, 'a')
    b = mk_lesson(db, 'b')
    place = prime.Place('/home/u/code/x', 'x', ())
    served = [prime.Served(i, 'behavior', 'r', 'global', None, 0) for i in (a, b)]
    recent = prime.log(db, tool='cli', via='prime', where=place, served=served)
    old = prime.log(db, tool='cli', via='prime', where=place, served=served)
    db.execute("update serves set at = now() - interval '25 hours' where id = %s", (old,))
    db.execute("update serves set at = now() - interval '23 hours' where id = %s", (recent,))
    out = status(capsys).splitlines()
    assert out[-1] == 'served 24h: 1 sessions, 2 lessons'
    assert out[-2].startswith('lessons ')


def test_status_remembered_waiting_line(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    assert not any(line.startswith('remembered') for line in status(capsys).splitlines())
    db.execute("insert into remembered (text) values ('fresh')")
    db.execute("insert into remembered (text, error) values ('retry', 'x')")
    db.execute("insert into remembered (text, error) values ('dead', 'gave up: boom')")
    db.execute("insert into remembered (text, filed_at) values ('done', now())")
    out = status(capsys).splitlines()
    assert out[-1] == 'remembered 2 waiting'
    assert out[-2].startswith('served 24h:')
