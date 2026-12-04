import http.server
import socket
import threading
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import sql

from brain_dongle import cli, dream, embed, lessons, llm, reflect
from brain_dongle.commands import dream as dream_cmd
from brain_dongle.db import connect
from tests.conftest import CliEnv, base_url, schema_url
from tests.fakeembed import FakeEmbed
from tests.fakellm import FakeLLM
from tests.test_lessons import EMBED_MODEL, RULE, merge, mk_lesson, refl
from tests.test_reflect import CORRECTION, MODEL, seed

SCREEN = {'signal': 'pushback', 'why': 'rejected it'}
# Every fixture episode ended on 2026-12-01; this is long after, so an episode with no next one is still ready.
NOW = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
UNTIL = datetime(2026, 12, 3, 13, 0, tzinfo=UTC)


@dataclass
class Env:
    db: psycopg.Connection
    llm: FakeLLM
    emb: FakeEmbed
    chat: llm.Chat
    embedder: embed.Embedder

    def stop(self) -> None:
        self.llm.stop()
        self.emb.stop()


def build(db: psycopg.Connection, mode: str | None = None, replies: dict[str, Any] | None = None) -> Env:
    fake = FakeLLM(mode, replies if replies is not None else {'screen': SCREEN, 'lesson': CORRECTION}).start()
    emb = FakeEmbed().start()
    return Env(db, fake, emb, llm.Chat(fake.url, MODEL), embed.Embedder(emb.url, EMBED_MODEL))


@pytest.fixture
def env(db: psycopg.Connection) -> Iterator[Env]:
    e = build(db)
    yield e
    e.stop()


@pytest.fixture
def quiet(db: psycopg.Connection) -> Iterator[Env]:
    """Every episode screens as `none`: no lesson, no merge."""
    e = build(db, replies={})
    yield e
    e.stop()


def seed_many(db: psycopg.Connection, n: int, prefix: str = 's') -> list[int]:
    """n sessions of one episode each, with no next episode (ready once 24 h have passed)."""
    return [seed(db, [f'ask {i}'], sid=f'{prefix}-{i}')[0] for i in range(n)]


def go(e: Env, **kw: Any) -> dream.Result:
    params: dict[str, Any] = {
        'now': NOW,
        'until': None,
        'limit': None,
        'concurrency': 1,
        'busy': lambda: 0,
        'sleep': lambda seconds: None,
        'clock': lambda: NOW,
    }
    params.update(kw)
    return dream.run(e.db, e.chat, e.embedder, EMBED_MODEL, MODEL, **params)


def runs(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        'select status, reflected, corrections, lessons_new, lessons_reinforced, lessons_narrowed, lessons_replaced,'
        ' error, finished_at is not null from dream_runs order by id'
    ).fetchall()


def support(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        "select lesson_id, episode_id from lesson_evidence where stance = 'support' order by lesson_id, episode_id"
    ).fetchall()


def reflected_ids(db: psycopg.Connection) -> list[int]:
    return [r[0] for r in db.execute('select episode_id from reflections order by episode_id').fetchall()]


# --- acceptance: parallel reflection, one writer ---


def test_parallel_same_lesson_gives_one_lesson_with_two_supports(env: Env) -> None:
    a, b = seed_many(env.db, 2)
    env.llm.delay = 0.3
    env.llm.replies['merge'] = merge('reinforce', 1, status='live', why='same rule')
    result = go(env, concurrency=2)
    assert env.llm.max_in_flight == 2
    assert (result.reflected, result.new, result.reinforced) == (2, 1, 1)
    assert env.db.execute('select count(*) from lessons').fetchone() == (1,)
    assert support(env.db) == [(1, a), (1, b)]
    assert runs(env.db) == [('ok', 2, 2, 1, 1, 0, 0, None, True)]


def test_a_second_run_while_the_lock_is_held_exits_1(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text(
        f'llm_url = "{env.llm.url}"\nllm_model = "{MODEL}"\nembed_url = "{env.emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    )
    seed_many(env.db, 1)
    other = connect(cli_env.url)
    try:
        other.execute(f'select pg_advisory_lock({dream.LOCK_KEY_SQL})')
        other.execute("insert into dream_runs (status, model, prompt_version) values ('running', %s, 'r1')", (MODEL,))
        capsys.readouterr()
        assert cli.main(['dream']) == 1
        out = capsys.readouterr()
        assert out.err == 'bdongle dream: another run is active\n'
        assert out.out == ''
        assert [r[0] for r in runs(env.db)] == ['running']
        assert env.llm.requests == []
    finally:
        other.close()
    # the lock goes with the other connection; the next run proceeds and sweeps the dead row
    assert cli.main(['dream']) == 0


@pytest.mark.parametrize('action', ['narrow', 'replace'])
def test_narrow_and_replace_are_counted_from_the_action_taken(env: Env, action: str) -> None:
    (e,) = seed_many(env.db, 1)
    env.llm.replies['lesson'] = {**CORRECTION, 'kind': 'fact', 'lesson': 'Use a cache in demo.'}
    lid = mk_lesson(env.db, RULE, kind='fact')
    env.llm.replies['merge'] = merge(action, lid, ('repo', 'demo') if action == 'narrow' else None)
    result = go(env)
    assert (result.narrowed, result.replaced) == ((1, 0) if action == 'narrow' else (0, 1))
    assert (result.new, result.reinforced) == (0, 0)
    (row,) = runs(env.db)
    assert row[5:7] == ((1, 0) if action == 'narrow' else (0, 1))
    assert support(env.db) == [(2, e)]


def test_failed_merge_keeps_the_reflection_and_catch_up_applies_it(env: Env) -> None:
    a, b = seed_many(env.db, 2)
    env.llm.replies['merge'] = merge('reinforce', 1, status='live')
    env.llm.fail_from = 5  # ep a: screen, lesson (apply is new, no merge); ep b: screen, lesson, merge fails
    with pytest.raises(dream.DreamFailed) as caught:
        go(env)
    assert str(caught.value) == 'HTTP 500'
    assert isinstance(caught.value.__cause__, llm.LLMError)
    assert caught.value.result.reflected == 2
    assert reflected_ids(env.db) == [a, b]
    assert support(env.db) == [(1, a)]
    assert runs(env.db)[0][0:2] == ('failed', 2)
    assert runs(env.db)[0][7] == 'HTTP 500'
    env.llm.fail_from = None
    result = go(env)
    assert (result.reflected, result.reinforced, result.status) == (0, 1, 'ok')
    assert support(env.db) == [(1, a), (1, b)]
    assert runs(env.db)[1][0:5] == ('ok', 0, 0, 0, 1)


# --- the queue ---


def test_five_ready_at_concurrency_two(quiet: Env) -> None:
    seed_many(quiet.db, 5)
    quiet.llm.delay = 0.05
    result = go(quiet, concurrency=2)
    assert (result.reflected, result.status, result.left) == (5, 'ok', 0)
    assert quiet.llm.max_in_flight <= 2
    assert runs(quiet.db) == [('ok', 5, 0, 0, 0, 0, 0, None, True)]
    again = go(quiet, concurrency=2)
    assert (again.reflected, again.status) == (0, 'ok')
    assert [r[0] for r in runs(quiet.db)] == ['ok', 'ok']
    assert len(quiet.llm.requests) == 5


def test_ready_needs_a_next_episode_or_24_hours(quiet: Env) -> None:
    first, last = seed(quiet.db, ['one', 'two'])
    ended = quiet.db.execute('select ended_at from episodes where id = %s', (last,)).fetchone()
    assert ended is not None
    result = go(quiet, now=ended[0] + timedelta(hours=1))
    assert (result.reflected, result.left) == (1, 0)
    assert reflected_ids(quiet.db) == [first]
    result = go(quiet, now=ended[0] + timedelta(hours=25))
    assert (result.reflected, result.left) == (1, 0)
    assert reflected_ids(quiet.db) == [first, last]


def test_oldest_started_first_then_id(quiet: Env) -> None:
    a, b, c = seed_many(quiet.db, 3)
    quiet.db.execute("update episodes set started_at = '2026-11-01T10:00:00Z' where id = %s", (c,))
    quiet.db.execute("update episodes set started_at = '2026-11-02T10:00:00Z' where id in (%s, %s)", (a, b))
    assert dream.ready_ids(quiet.db, MODEL, NOW) == [c, a, b]
    go(quiet, limit=1)
    assert reflected_ids(quiet.db) == [c]


def test_a_correction_with_a_reinforce_merge(env: Env) -> None:
    a, b = seed_many(env.db, 2)
    env.llm.replies['merge'] = merge('reinforce', 1, status='live')
    result = go(env)
    assert (result.reflected, result.pushback, result.corrections) == (2, 2, 2)
    assert (result.new, result.reinforced, result.narrowed, result.replaced) == (1, 1, 0, 0)
    assert support(env.db) == [(1, a), (1, b)]
    assert env.llm.names().count('merge') == 1


def test_flagged_corrections_count_as_corrections_not_pushback(env: Env) -> None:
    (e,) = seed_many(env.db, 1)
    env.db.execute('update episodes set corrections = 2 where id = %s', (e,))
    result = go(env)
    assert (result.reflected, result.pushback, result.corrections) == (1, 0, 1)
    assert 'screen' not in env.llm.names()


# --- yield ---


def test_waits_while_someone_else_uses_the_server(quiet: Env) -> None:
    seed_many(quiet.db, 1)
    quiet.llm.running = 3
    checks: list[int | None] = []
    waits: list[tuple[float, int]] = []

    def busy() -> int | None:
        checks.append(llm.running(quiet.llm.url))
        if len(checks) >= 3:
            quiet.llm.running = 0
        return checks[-1]

    def sleep(seconds: float) -> None:
        waits.append((seconds, len(quiet.llm.requests)))
        if len(waits) >= 2:
            quiet.llm.running = 0

    result = go(quiet, busy=busy, sleep=sleep)
    assert result.reflected == 1
    assert waits == [(30, 0), (30, 0)]
    assert checks[:3] == [3, 3, 0]


def test_our_own_requests_are_not_someone_else(quiet: Env) -> None:
    seed_many(quiet.db, 3)
    quiet.llm.delay = 0.2
    waits: list[float] = []
    seen: list[int | None] = []

    def busy() -> int | None:
        seen.append(llm.running(quiet.llm.url))
        return seen[-1]

    result = go(quiet, concurrency=3, busy=busy, sleep=waits.append)
    assert result.reflected == 3
    assert waits == []
    assert max(x for x in seen if x is not None) >= 1


def test_nometrics_proceeds_and_notes_once(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    e = build(db, mode='nometrics', replies={})
    try:
        seed_many(db, 3)
        capsys.readouterr()
        result = go(e, busy=lambda: llm.running(e.llm.url))
        err = capsys.readouterr().err
    finally:
        e.stop()
    assert result.reflected == 3
    assert err.count('bdongle dream: metrics unreadable; not yielding') == 1
    assert err.count('\n') == 1


# --- window and limit ---


def test_the_window_closes_after_the_second_submission(quiet: Env) -> None:
    seed_many(quiet.db, 5)
    reads = []

    def clock() -> datetime:
        reads.append(1)
        return UNTIL - timedelta(minutes=1) if len(reads) <= 2 else UNTIL

    result = go(quiet, until=UNTIL, clock=clock)
    assert (result.reflected, result.status, result.hit_until, result.left) == (2, 'stopped', True, 3)
    assert runs(quiet.db)[0][:2] == ('stopped', 2)


def test_reaching_until_while_waiting_stops_with_nothing_reflected(quiet: Env) -> None:
    seed_many(quiet.db, 2)
    result = go(quiet, until=UNTIL, busy=lambda: 5, sleep=lambda s: None, clock=lambda: UNTIL)
    assert (result.reflected, result.status, result.hit_until) == (0, 'stopped', True)
    assert quiet.llm.requests == []


def test_limit_stops_with_ready_episodes_left(quiet: Env) -> None:
    seed_many(quiet.db, 5)
    result = go(quiet, limit=3)
    assert (result.reflected, result.left, result.status, result.hit_until) == (3, 2, 'stopped', False)


def test_limit_equal_to_the_queue_is_ok(quiet: Env) -> None:
    seed_many(quiet.db, 3)
    result = go(quiet, limit=3)
    assert (result.reflected, result.left, result.status) == (3, 0, 'ok')


# --- runs table ---


def test_an_older_running_row_is_marked_interrupted(quiet: Env) -> None:
    quiet.db.execute("insert into dream_runs (status, model, prompt_version) values ('running', 'x', 'r0')")
    go(quiet)
    rows = quiet.db.execute('select status, error, finished_at is not null from dream_runs order by id').fetchall()
    assert rows == [('failed', 'interrupted', True), ('ok', None, True)]


def test_the_lock_is_released_after_a_run(quiet: Env) -> None:
    go(quiet)
    go(quiet)
    assert quiet.db.execute(f'select pg_try_advisory_lock({dream.LOCK_KEY_SQL})').fetchone() == (True,)
    quiet.db.execute(f'select pg_advisory_unlock({dream.LOCK_KEY_SQL})')


def test_the_lock_is_held_for_the_whole_run(quiet: Env, test_schema: str) -> None:
    seed_many(quiet.db, 3)
    other = connect(schema_url(test_schema))
    tries: list[Any] = []

    def busy() -> int | None:
        row = other.execute(f'select pg_try_advisory_lock({dream.LOCK_KEY_SQL})').fetchone()
        tries.append(row[0] if row else None)
        if row and row[0]:
            other.execute(f'select pg_advisory_unlock({dream.LOCK_KEY_SQL})')
        return 0

    try:
        go(quiet, busy=busy)
    finally:
        other.close()
    assert tries == [False, False, False]


def test_a_lock_held_in_another_schema_does_not_block_this_run(quiet: Env, test_schema: str) -> None:
    seed_many(quiet.db, 1)
    name = f'{test_schema}_other'
    admin = connect(base_url())
    admin.execute(sql.SQL('create schema {}').format(sql.Identifier(name)))
    other = connect(schema_url(name))
    try:
        other.execute(f'select pg_advisory_lock({dream.LOCK_KEY_SQL})')
        assert go(quiet).reflected == 1
        other.execute(f'select pg_advisory_unlock({dream.LOCK_KEY_SQL})')
    finally:
        other.close()
        admin.execute(sql.SQL('drop schema {} cascade').format(sql.Identifier(name)))
        admin.close()


def test_a_worker_failure_saves_the_finished_ones_and_raises(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_env.config.write_text(
        f'llm_url = "{env.llm.url}"\nllm_model = "{MODEL}"\nembed_url = "{env.emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    )
    a, _b, _c = seed_many(env.db, 3)
    env.llm.fail_from = 3
    capsys.readouterr()
    assert cli.main(['dream', '--concurrency', '1']) == 1
    out = capsys.readouterr()
    assert out.out.startswith('reflected 1 (pushback 1, corrections 1), lessons new 1, reinforced 0')
    assert out.err == 'bdongle dream: HTTP 500\n'
    assert reflected_ids(env.db) == [a]
    (row,) = runs(env.db)
    assert row[:2] == ('failed', 1)
    assert row[7] == 'HTTP 500'
    assert row[8] is True


def test_the_workers_never_use_the_database(quiet: Env) -> None:
    seed_many(quiet.db, 4)
    main = threading.get_ident()
    seen: set[int] = set()
    original = reflect.reflect

    def spy(chat: llm.Chat, ctx: reflect.Context) -> reflect.Reflection:
        seen.add(threading.get_ident())
        return original(chat, ctx)

    real_apply, real_save = lessons.apply, reflect.save
    where: list[int] = []

    def watch_save(conn: psycopg.Connection, r: reflect.Reflection) -> None:
        where.append(threading.get_ident())
        real_save(conn, r)

    def watch_apply(*a: Any) -> Any:
        where.append(threading.get_ident())
        return real_apply(*a)

    mp = pytest.MonkeyPatch()
    mp.setattr(reflect, 'reflect', spy)
    mp.setattr(reflect, 'save', watch_save)
    mp.setattr(lessons, 'apply', watch_apply)
    try:
        go(quiet, concurrency=2)
    finally:
        mp.undo()
    assert main not in seen
    assert set(where) == {main}


# --- repeat_rate ---


def _corrected(db: psycopg.Connection, episodes: list[int], lesson: int | None = 1) -> None:
    for e in episodes:
        reflect.save(db, refl(e))
    if lesson is not None:
        mk_lesson(db, RULE)
        for e in episodes:
            db.execute(
                "insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, 'support')", (lesson, e)
            )


def _times(db: psycopg.Connection, first: int, second: int) -> None:
    db.execute("update episodes set started_at = '2026-12-01T10:00:00Z' where id = %s", (first,))
    db.execute("update episodes set started_at = '2026-12-02T10:00:00Z' where id = %s", (second,))


SINCE = datetime(2026, 11, 1, tzinfo=UTC)


def test_repeat_rate_across_sessions(db: psycopg.Connection) -> None:
    a, b = seed_many(db, 2)
    _times(db, a, b)
    _corrected(db, [a, b])
    assert dream.repeat_rate(db, MODEL, SINCE) == (1, 2)


def test_repeat_rate_in_one_session_is_not_a_repeat(db: psycopg.Connection) -> None:
    a, b = seed(db, ['one', 'two'])
    _times(db, a, b)
    _corrected(db, [a, b])
    assert dream.repeat_rate(db, MODEL, SINCE) == (0, 2)


def test_repeat_rate_ignores_older_corrections_and_other_models(db: psycopg.Connection) -> None:
    a, b = seed_many(db, 2)
    _times(db, a, b)
    _corrected(db, [a, b])
    assert dream.repeat_rate(db, MODEL, datetime(2026, 12, 2, tzinfo=UTC)) == (1, 1)
    assert dream.repeat_rate(db, 'other-model', SINCE) == (0, 0)


# --- llm.running ---


def _metrics_server(text: str) -> tuple[http.server.ThreadingHTTPServer, str]:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200 if self.path == '/metrics' else 404)
            self.end_headers()
            self.wfile.write(text.encode())

        def log_message(self, format: str, *args: Any) -> None:
            pass

    server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f'http://127.0.0.1:{server.server_address[1]}/v1/'


def test_running_sums_every_label_set() -> None:
    text = (
        '# HELP vllm:num_requests_running running\n'
        'vllm:num_requests_running{engine="0",model_name="a"} 1.0\n'
        'vllm:num_requests_running{engine="1",model_name="a"} 2.0\n'
        'vllm:num_requests_waiting{engine="0",model_name="a"} 9.0\n'
    )
    server, url = _metrics_server(text)
    try:
        assert llm.running(url) == 3
    finally:
        server.shutdown()
        server.server_close()


def test_running_is_none_without_the_sample() -> None:
    server, url = _metrics_server('vllm:num_requests_waiting 4.0\n')
    try:
        assert llm.running(url) is None
    finally:
        server.shutdown()
        server.server_close()


def test_running_is_none_on_a_refused_connection() -> None:
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    sock.close()
    assert llm.running(f'http://127.0.0.1:{port}/v1/') is None


def test_running_reads_the_fake(env: Env) -> None:
    env.llm.running = 4
    assert llm.running(env.llm.url) == 4


# --- command ---


def configure(env: Env, cli_env: CliEnv) -> None:
    cli_env.config.write_text(
        f'llm_url = "{env.llm.url}"\nllm_model = "{MODEL}"\nembed_url = "{env.emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    )


def test_the_command_needs_llm_and_embed_config(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    cli_env.config.write_text('llm_url = "http://127.0.0.1:1/v1/"\nllm_model = "m"\n')
    capsys.readouterr()
    assert cli.main(['dream']) == 1
    assert capsys.readouterr().err == 'bdongle dream: llm_url/llm_model and embed_url/embed_model must be configured\n'


def test_the_command_prints_the_counts_line(env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    configure(env, cli_env)
    seed_many(env.db, 2)
    env.llm.replies['merge'] = merge('reinforce', 1)
    capsys.readouterr()
    assert cli.main(['dream', '--concurrency', '2']) == 0
    assert capsys.readouterr().out == (
        'reflected 2 (pushback 2, corrections 2), lessons new 1, reinforced 1, narrowed 0, replaced 0, left 0\n'
    )
    assert cli.main(['dream']) == 0
    assert capsys.readouterr().out == (
        'reflected 0 (pushback 0, corrections 0), lessons new 0, reinforced 0, narrowed 0, replaced 0, left 0\n'
    )


def test_the_command_reports_limit_without_a_stop_line(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(env, cli_env)
    env.llm.replies.pop('screen')
    seed_many(env.db, 3)
    capsys.readouterr()
    assert cli.main(['dream', '--limit', '2']) == 0
    assert capsys.readouterr().out == (
        'reflected 2 (pushback 0, corrections 0), lessons new 0, reinforced 0, narrowed 0, replaced 0, left 1\n'
    )


def test_the_command_says_when_it_stopped_at_until(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    configure(env, cli_env)
    env.llm.replies.pop('screen')
    seed_many(env.db, 4)
    start = datetime(2026, 12, 3, 10, 0).astimezone()
    reads: list[int] = []

    def fake_now() -> datetime:
        reads.append(1)
        return start if len(reads) <= 3 else start + timedelta(minutes=31)

    monkeypatch.setattr(dream_cmd, 'now', fake_now)
    monkeypatch.setattr(dream_cmd, 'sleep', lambda seconds: None)
    capsys.readouterr()
    assert cli.main(['dream', '--until', '10:30']) == 0
    assert capsys.readouterr().out.splitlines() == [
        'reflected 2 (pushback 0, corrections 0), lessons new 0, reinforced 0, narrowed 0, replaced 0, left 2',
        'stopped at --until 10:30',
    ]


def test_until_is_the_next_time_it_occurs() -> None:
    start = datetime(2026, 12, 3, 10, 0).astimezone()
    later = dream_cmd.next_occurrence(start, 10, 30)
    assert (later.hour, later.minute, later.day) == (10, 30, 3)
    tomorrow = dream_cmd.next_occurrence(start, 9, 30)
    assert (tomorrow.hour, tomorrow.minute, tomorrow.day) == (9, 30, 4)
    same = dream_cmd.next_occurrence(start, 10, 0)
    assert same.day == 4
    assert later.tzinfo is not None


@pytest.mark.parametrize('bad', ['25:00', '9', 'ab:cd', '10:60'])
def test_a_bad_until_is_a_usage_error(bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(['dream', '--until', bad])
    assert caught.value.code == 2


def test_concurrency_must_be_at_least_one(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli.main(['dream', '--concurrency', '0'])
    assert caught.value.code == 2


def test_the_default_concurrency_is_eight() -> None:
    args = cli.build_parser().parse_args(['dream'])
    assert args.concurrency == 8
    assert args.until is None
    assert args.limit is None


def test_chat_wrapper_counts_open_requests(env: Env) -> None:
    env.llm.delay = 0.2
    counted = dream.Counting(env.chat)
    assert counted.model == MODEL
    seen: list[int] = []
    done = threading.Event()

    def call() -> None:
        counted.complete_json([{'role': 'user', 'content': 'x'}], 'screen', reflect.SCREEN_SCHEMA)
        done.set()

    worker = threading.Thread(target=call)
    worker.start()
    for _ in range(200):
        if env.llm.in_flight:
            seen.append(counted.open)
            break
        done.wait(0.01)
    worker.join()
    assert seen == [1]
    assert counted.open == 0
