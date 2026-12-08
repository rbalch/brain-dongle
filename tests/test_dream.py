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

from brain_dongle import cli, dream, embed, lessons, llm, reflect, remember
from brain_dongle.commands import dream as dream_cmd
from brain_dongle.db import connect
from tests.conftest import CliEnv, base_url, schema_url
from tests.fakeembed import FakeEmbed
from tests.fakellm import FakeLLM
from tests.test_lessons import (
    EMBED_MODEL,
    REPO_X,
    RULE,
    X,
    evidence,
    merge,
    mk_lesson,
    refl,
    seed_evidence,
    sessions_on,
)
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
    env.llm.replies['merge'] = merge('reinforce', 1, why='same rule')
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
        other.execute(
            "insert into dream_runs (status, model, prompt_version) values ('running', %s, %s)",
            (MODEL, reflect.PROMPT_VERSION),
        )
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
    env.llm.replies['merge'] = merge('reinforce', 1)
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
    env.llm.replies['merge'] = merge('reinforce', 1)
    result = go(env)
    assert (result.reflected, result.pushback, result.corrections) == (2, 2, 2)
    assert (result.new, result.reinforced, result.narrowed, result.replaced) == (1, 1, 0, 0)
    assert support(env.db) == [(1, a), (1, b)]
    assert env.llm.names().count('merge') == 1


def test_a_corrected_episode_is_screened_and_never_flagged(env: Env) -> None:
    (e,) = seed_many(env.db, 1)
    env.db.execute('update episodes set corrections = 2 where id = %s', (e,))
    result = go(env)
    assert (result.reflected, result.pushback, result.corrections) == (1, 1, 1)
    assert 'screen' in env.llm.names()
    assert env.db.execute('select signal from reflections').fetchall() == [('pushback',)]


def test_a_remember_lesson_is_not_a_correction_but_still_merges(db: psycopg.Connection) -> None:
    e = build(db, replies={'screen': {'signal': 'remember', 'why': 'w'}, 'lesson': CORRECTION})
    try:
        a, b = seed_many(db, 2)
        e.llm.replies['merge'] = merge('reinforce', 1)
        result = go(e)
        assert (result.reflected, result.pushback, result.corrections) == (2, 2, 0)
        assert (result.new, result.reinforced) == (1, 1)
        assert support(db) == [(1, a), (1, b)]
        assert e.llm.names().count('merge') == 1
    finally:
        e.stop()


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


def test_repeat_rate_counts_pushback_and_not_remember(db: psycopg.Connection) -> None:
    a, b, c = seed_many(db, 3)
    _times(db, a, b)
    db.execute("update episodes set started_at = '2026-12-03T10:00:00Z' where id = %s", (c,))
    mk_lesson(db, RULE)
    reflect.save(db, refl(a))
    reflect.save(db, refl(b, signal='pushback'))
    reflect.save(db, refl(c, signal='remember'))
    for e in (a, b, c):
        db.execute("insert into lesson_evidence (lesson_id, episode_id, stance) values (1, %s, 'support')", (e,))
    assert dream.repeat_rate(db, MODEL, SINCE) == (1, 2)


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
    threading.Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True).start()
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
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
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


# --- DR-11: one bad model reply skips one episode ---


@pytest.mark.parametrize(
    ('message', 'bad'),
    [
        ('bad response: cut off', True),
        ('bad response: invalid lesson', True),
        ('HTTP 500', False),
        ('TimeoutError', False),
        ('URLError', False),
    ],
)
def test_is_bad_reply(message: str, bad: bool) -> None:
    assert reflect.is_bad_reply(llm.LLMError(message)) is bad


def failures(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        'select episode_id, model, prompt_version, attempts, last_error from reflect_failures order by episode_id'
    ).fetchall()


def test_record_failure_inserts_then_counts_up(db: psycopg.Connection) -> None:
    (e,) = seed_many(db, 1)
    reflect.record_failure(db, e, MODEL, 'bad response: cut off')
    reflect.record_failure(db, e, MODEL, 'bad response: invalid signal')
    assert reflect.MAX_ATTEMPTS == 2
    assert failures(db) == [(e, MODEL, reflect.PROMPT_VERSION, 2, 'bad response: invalid signal')]


def seed_marked(db: psycopg.Connection, n: int = 3) -> list[int]:
    """n one-episode sessions whose asks are BAD-EP-<i>."""
    return [seed(db, [f'BAD-EP-{i}'], sid=f'm-{i}')[0] for i in range(n)]


def text_of(request: dict[str, Any]) -> str:
    return '\n'.join(m['content'] for m in request['messages'])


def test_a_cut_off_reply_skips_that_episode_and_the_run_goes_on(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(quiet, cli_env)
    a, b, c = seed_marked(quiet.db)
    quiet.llm.cut_when = 'BAD-EP-1'
    capsys.readouterr()
    assert cli.main(['dream']) == 0
    out = capsys.readouterr()
    assert out.out.startswith('reflected 2 (pushback 0, corrections 0)')
    assert 'failed 1' in out.out
    assert out.err == ''
    assert reflected_ids(quiet.db) == [a, c]
    assert failures(quiet.db) == [(b, MODEL, reflect.PROMPT_VERSION, 1, 'bad response: cut off')]
    assert quiet.db.execute('select status, episodes_failed from dream_runs').fetchall() == [('ok', 1)]


def test_the_counts_line_has_no_failed_text_without_failures(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(quiet, cli_env)
    seed_marked(quiet.db)
    capsys.readouterr()
    assert cli.main(['dream']) == 0
    assert 'failed' not in capsys.readouterr().out


def test_a_second_bad_reply_makes_two_attempts_and_a_third_run_never_asks(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(quiet, cli_env)
    _a, b, _c = seed_marked(quiet.db)
    quiet.llm.cut_when = 'BAD-EP-1'
    assert cli.main(['dream']) == 0
    assert dream.ready_count(quiet.db, MODEL, NOW) == 1
    assert cli.main(['dream']) == 0
    assert failures(quiet.db)[0][:4] == (b, MODEL, reflect.PROMPT_VERSION, 2)
    assert dream.ready_count(quiet.db, MODEL, NOW) == 0
    assert dream.ready_ids(quiet.db, MODEL, NOW) == []
    seen = len(quiet.llm.requests)
    capsys.readouterr()
    assert cli.main(['dream']) == 0
    assert len(quiet.llm.requests) == seen
    assert 'failed' not in capsys.readouterr().out
    assert failures(quiet.db)[0][3] == 2


def test_a_failure_for_another_model_or_prompt_does_not_hide_the_episode(quiet: Env) -> None:
    (e,) = seed_many(quiet.db, 1)
    for model, version in (('other-model', reflect.PROMPT_VERSION), (MODEL, 'r0')):
        quiet.db.execute(
            'insert into reflect_failures (episode_id, model, prompt_version, attempts, last_error)'
            " values (%s, %s, %s, 5, 'x')",
            (e, model, version),
        )
    assert dream.ready_ids(quiet.db, MODEL, NOW) == [e]


def test_a_later_good_reflection_leaves_the_failure_row(quiet: Env) -> None:
    (e,) = seed_many(quiet.db, 1)
    reflect.record_failure(quiet.db, e, MODEL, 'bad response: cut off')
    result = go(quiet)
    assert result.reflected == 1
    assert failures(quiet.db)[0][3] == 1


@pytest.mark.parametrize('why', ['bad response: invalid lesson', 'bad response: invalid signal'])
def test_other_bad_replies_from_the_worker_skip_too(quiet: Env, why: str) -> None:
    a, b = seed_marked(quiet.db, 2)
    if why.endswith('signal'):
        quiet.llm.replies['screen'] = [
            {'contains': 'BAD-EP-1', 'reply': {'signal': 'sideways', 'why': 'x'}},
            {'reply': {'signal': 'none', 'why': 'x'}},
        ]
    else:
        quiet.llm.replies['screen'] = [
            {'contains': 'BAD-EP-1', 'reply': {'signal': 'pushback', 'why': 'x'}},
            {'reply': {'signal': 'none', 'why': 'x'}},
        ]
        quiet.llm.replies['lesson'] = {**CORRECTION, 'lesson': '  '}
    result = go(quiet)
    assert (result.status, result.reflected, result.episodes_failed) == ('ok', 1, 1)
    assert failures(quiet.db) == [(b, MODEL, reflect.PROMPT_VERSION, 1, why)]
    assert reflected_ids(quiet.db) == [a]


def test_a_bad_reply_with_concurrency_is_matched_to_its_episode(quiet: Env) -> None:
    ids = seed_marked(quiet.db, 5)
    quiet.llm.cut_when = 'BAD-EP-3'
    result = go(quiet, concurrency=4)
    assert result.episodes_failed == 1
    assert [f[0] for f in failures(quiet.db)] == [ids[3]]
    assert reflected_ids(quiet.db) == sorted(set(ids) - {ids[3]})


def stored_corrections(env: Env) -> tuple[int, int]:
    """Two stored corrections with no support row, and one live lesson so each apply asks for a merge."""
    a, b = seed_many(env.db, 2)
    mk_lesson(env.db, 'An existing rule about caches.')
    reflect.save(env.db, refl(a, 'Rule A MARK-A'))
    reflect.save(env.db, refl(b, 'Rule B'))
    env.llm.replies['merge'] = merge('new')
    return a, b


def test_a_bad_merge_in_catch_up_is_recorded_and_the_run_goes_on(env: Env) -> None:
    a, b = stored_corrections(env)
    env.llm.cut_when = 'MARK-A'
    result = go(env)
    assert (result.status, result.episodes_failed) == ('ok', 1)
    assert failures(env.db) == [(a, MODEL, reflect.PROMPT_VERSION, 1, 'bad response: cut off')]
    assert [s[1] for s in support(env.db)] == [b]
    go(env)
    assert failures(env.db)[0][3] == 2
    seen = len(env.llm.requests)
    again = go(env)
    assert again.episodes_failed == 0
    assert not any('MARK-A' in text_of(r) for r in env.llm.requests[seen:])
    assert failures(env.db)[0][3] == 2


def test_a_bad_merge_of_a_new_reflection_is_recorded_against_it(env: Env) -> None:
    mk_lesson(env.db, 'An existing rule about caches.')
    (e,) = seed_many(env.db, 1)
    env.llm.replies['merge'] = merge('new')
    env.llm.cut_when = 'proposed'
    result = go(env)
    assert (result.status, result.reflected, result.episodes_failed) == ('ok', 1, 1)
    assert reflected_ids(env.db) == [e]
    assert [f[0] for f in failures(env.db)] == [e]


def test_an_http_500_for_one_episode_still_fails_the_run(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(quiet, cli_env)
    seed_marked(quiet.db)
    quiet.llm.fail_when = 'BAD-EP-1'
    capsys.readouterr()
    assert cli.main(['dream']) == 1
    assert capsys.readouterr().err == 'bdongle dream: HTTP 500\n'
    assert failures(quiet.db) == []
    assert quiet.db.execute('select status, episodes_failed from dream_runs').fetchall() == [('failed', 0)]


def test_five_bad_replies_in_a_row_fail_the_run(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(quiet, cli_env)
    ids = seed_marked(quiet.db, 5)
    quiet.llm.cut_when = 'BAD-EP'
    capsys.readouterr()
    assert cli.main(['dream']) == 1
    out = capsys.readouterr()
    assert dream.BAD_STREAK == 5
    assert out.err == 'bdongle dream: 5 bad replies in a row (last: bad response: cut off)\n'
    assert quiet.db.execute('select status, episodes_failed, error from dream_runs').fetchall() == [
        ('failed', 5, '5 bad replies in a row (last: bad response: cut off)')
    ]
    assert [f[0] for f in failures(quiet.db)] == ids


def test_a_good_reply_resets_the_bad_streak(quiet: Env) -> None:
    for i, ask in enumerate(['BAD-EP-0'] * 4 + ['GOOD-EP'] + ['BAD-EP-1'] * 4):
        seed(quiet.db, [ask], sid=f'streak-{i}')
    quiet.llm.cut_when = 'BAD-EP'
    result = go(quiet)
    assert (result.status, result.reflected, result.episodes_failed) == ('ok', 1, 8)


def test_bad_merges_count_toward_the_streak(env: Env) -> None:
    mk_lesson(env.db, 'An existing rule about caches.')
    seed_many(env.db, 5)
    env.llm.replies['merge'] = merge('new')
    env.llm.cut_when = 'proposed'
    with pytest.raises(dream.DreamFailed) as caught:
        go(env)
    assert str(caught.value) == '5 bad replies in a row (last: bad response: cut off)'


def test_catch_up_skips_only_a_failure_newer_than_the_reflection(env: Env) -> None:
    a, b = stored_corrections(env)
    env.db.execute(
        'insert into reflect_failures (episode_id, model, prompt_version, attempts, last_error)'
        " values (%s, %s, %s, 2, 'bad response: cut off')",
        (a, MODEL, reflect.PROMPT_VERSION),
    )
    env.db.execute("update reflect_failures set last_failed_at = now() + interval '1 hour'")
    go(env)
    assert [s[1] for s in support(env.db)] == [b]
    # the reflection was saved again after the failure: catch-up applies it
    env.db.execute("update reflect_failures set last_failed_at = now() - interval '1 hour'")
    go(env)
    assert sorted(s[1] for s in support(env.db)) == sorted([a, b])


def test_counting_keeps_the_chat_limits() -> None:
    default = dream.Counting(llm.Chat('http://x/', 'm'))
    assert (default.max_tokens, default.timeout) == (16384, 900)
    other = dream.Counting(llm.Chat('http://x/', 'm', timeout=7, max_tokens=99))
    assert (other.max_tokens, other.timeout) == (99, 7)


# --- filing the remember queue ---

REMEMBER_REPLY = {
    'lesson': 'Run make check before every push.',
    'kind': 'workflow',
    'scope_type': 'global',
    'scope_value': None,
}


def queue_remembered(db: psycopg.Connection, n: int = 1, text: str = 'Always run make check.') -> list[int]:
    ids = []
    for i in range(n):
        row = db.execute('insert into remembered (text) values (%s) returning id', (f'{text} {i}',)).fetchone()
        assert row is not None
        ids.append(row[0])
    return ids


def filed(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute('select id, filed_at is not null, lesson_id from remembered order by id').fetchall()


def test_dream_files_waiting_rows_before_any_episode(env: Env) -> None:
    env.llm.replies['remember'] = REMEMBER_REPLY
    env.llm.replies['merge'] = merge('new')
    seed_many(env.db, 2)
    queue_remembered(env.db, 2)
    result = go(env)
    assert (result.remembered_filed, result.remembered_failed, result.reflected) == (2, 0, 2)
    assert env.llm.names()[:2] == ['remember', 'remember']
    assert 'screen' in env.llm.names()[2:]
    assert all(f[1] for f in filed(env.db))


def test_limit_zero_files_the_queue_and_reflects_nothing(env: Env) -> None:
    env.llm.replies['remember'] = REMEMBER_REPLY
    env.llm.replies['merge'] = merge('new')
    seed_many(env.db, 2)
    queue_remembered(env.db, 2)
    result = go(env, limit=0)
    assert (result.remembered_filed, result.reflected) == (2, 0)
    assert set(env.llm.names()) <= {'remember', 'merge'}
    assert 'screen' not in env.llm.names()


def test_a_failed_catch_up_skips_filing(env: Env) -> None:
    seed_many(env.db, 1)
    go(env)  # reflect and apply: one lesson
    env.db.execute('delete from lesson_evidence')
    env.llm.replies['merge'] = merge('new')
    env.llm.fail_from = 1
    queue_remembered(env.db)
    with pytest.raises(dream.DreamFailed):
        go(env)
    assert filed(env.db)[0][1] is False
    assert 'remember' not in env.llm.names()


def test_filing_stops_at_until_and_skips_the_episodes(env: Env) -> None:
    seed_many(env.db, 2)
    queue_remembered(env.db, 2)
    reads: list[int] = []

    def clock() -> datetime:
        reads.append(1)
        return UNTIL - timedelta(minutes=1) if len(reads) <= 1 else UNTIL

    env.llm.replies['remember'] = REMEMBER_REPLY
    result = go(env, until=UNTIL, clock=clock)
    assert (result.remembered_filed, result.reflected, result.hit_until, result.status) == (1, 0, True, 'stopped')
    assert [f[1] for f in filed(env.db)] == [True, False]
    assert 'screen' not in env.llm.names()


def test_filing_stops_when_the_yield_wait_closes_the_window(env: Env) -> None:
    seed_many(env.db, 1)
    queue_remembered(env.db, 2)
    env.llm.replies['remember'] = REMEMBER_REPLY
    slept: list[float] = []
    now = {'t': UNTIL - timedelta(minutes=1)}

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now['t'] = UNTIL

    result = go(env, until=UNTIL, busy=lambda: 5, sleep=sleep, clock=lambda: now['t'])
    assert (result.remembered_filed, result.reflected, result.hit_until) == (0, 0, True)
    assert slept == [dream.YIELD_SECONDS]
    assert env.llm.requests == []


def test_filing_waits_while_others_use_the_spark(env: Env) -> None:
    env.llm.replies['remember'] = REMEMBER_REPLY
    queue_remembered(env.db)
    seen = iter([3, 2, 0])
    slept: list[float] = []
    result = go(env, busy=lambda: next(seen), sleep=slept.append)
    assert slept == [dream.YIELD_SECONDS] * 2
    assert result.remembered_filed == 1


def test_a_good_remember_reply_resets_the_bad_streak(env: Env) -> None:
    env.llm.replies['remember'] = REMEMBER_REPLY
    for i, text in enumerate(['BAD-R'] * 4 + ['GOOD-R'] + ['BAD-R'] * 4):
        queue_remembered(env.db, 1, f'{text}{i}')
    env.llm.cut_when = 'BAD-R'
    result = go(env)
    assert (result.status, result.remembered_filed, result.remembered_failed) == ('ok', 1, 8)


def test_five_bad_remember_replies_in_a_row_fail_the_run(env: Env) -> None:
    queue_remembered(env.db, 5, 'BAD-R')
    env.llm.cut_when = 'BAD-R'
    with pytest.raises(dream.DreamFailed) as caught:
        go(env)
    assert str(caught.value) == '5 bad replies in a row (last: bad response: cut off)'
    assert caught.value.result.remembered_failed == 5


def test_the_command_prints_the_remembered_counts(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(env, cli_env)
    env.llm.replies['remember'] = REMEMBER_REPLY
    env.llm.replies['merge'] = merge('new')
    queue_remembered(env.db, 2)
    capsys.readouterr()
    assert cli.main(['dream', '--limit', '0']) == 0
    assert capsys.readouterr().out.splitlines() == [
        'reflected 0 (pushback 0, corrections 0), lessons new 0, reinforced 0, narrowed 0, replaced 0, left 0',
        'remembered: 2 filed, 0 failed',
    ]
    assert cli.main(['dream']) == 0
    assert 'remembered' not in capsys.readouterr().out


def test_the_command_prints_the_remembered_counts_when_the_run_fails(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(env, cli_env)
    env.llm.replies['remember'] = REMEMBER_REPLY
    env.llm.fail_when = 'BOOM'
    queue_remembered(env.db, 1, 'fine')
    queue_remembered(env.db, 1, 'BOOM')
    capsys.readouterr()
    assert cli.main(['dream']) == 1
    out = capsys.readouterr()
    assert out.out.splitlines()[-1] == 'remembered: 1 filed, 0 failed'
    assert out.err == 'bdongle dream: HTTP 500\n'


def test_a_skipped_row_counts_as_neither_filed_nor_failed(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    queue_remembered(env.db)
    monkeypatch.setattr(remember, 'file', lambda *args, **kwargs: 'skipped')
    result = go(env)
    assert (result.remembered_filed, result.remembered_failed) == (0, 0)


# --- LQ-04: the judged promotion pass ---

JUDGE_OK = {'shows': True, 'says_everywhere': False, 'why': 'fine'}
JUDGE_EVERYWHERE = {'shows': True, 'says_everywhere': True, 'why': 'he said always'}
JUDGE_BAD = {'shows': 'maybe', 'says_everywhere': False, 'why': 'x'}


def at_bar(db: psycopg.Connection, rule: str = 'A rule', *, scope: tuple[str, str | None] = REPO_X) -> int:
    """A candidate with three supports from three sessions on three days in repo x. Returns its id."""
    eps = sessions_on(db, [(f'jd-{i}', X, i) for i in range(3)])
    lid = mk_lesson(db, rule, scope=scope, status='candidate')
    seed_evidence(db, lid, [(e, 'support') for e in eps])
    return lid


def share(db: psycopg.Connection, lid: int, rule: str) -> int:
    """Another candidate resting on the same three episodes as `lid`."""
    other = mk_lesson(db, rule, scope=REPO_X, status='candidate')
    rows = db.execute('select episode_id from lesson_evidence where lesson_id = %s', (lid,)).fetchall()
    seed_evidence(db, other, [(r[0], 'support') for r in rows])
    return other


def status_of_lesson(db: psycopg.Connection, lid: int) -> str:
    row = db.execute('select status from lessons where id = %s', (lid,)).fetchone()
    assert row is not None
    return row[0]


def promote_events(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        "select lesson_id, episode_id, detail from lesson_events where action = 'promote' order by id"
    ).fetchall()


def test_a_candidate_at_the_bar_is_judged_and_promoted_before_any_episode(quiet: Env) -> None:
    lid = at_bar(quiet.db)
    result = go(quiet, judge=True)
    assert (result.promoted, result.held, result.status) == (1, 0, 'ok')
    assert status_of_lesson(quiet.db, lid) == 'live'
    assert promote_events(quiet.db) == [(lid, None, 'judged')]
    assert quiet.llm.names()[:3] == ['judge'] * 3
    assert 'screen' in quiet.llm.names()[3:]


def test_a_one_repo_global_is_promoted_when_the_judge_finds_everywhere(quiet: Env) -> None:
    lid = at_bar(quiet.db, scope=('global', None))
    quiet.llm.replies['judge'] = JUDGE_EVERYWHERE
    result = go(quiet, judge=True)
    assert (result.promoted, result.held) == (1, 0)
    assert status_of_lesson(quiet.db, lid) == 'live'


def test_a_one_repo_global_without_everywhere_is_held_and_not_asked_again(quiet: Env) -> None:
    lid = at_bar(quiet.db, scope=('global', None))
    quiet.llm.replies['judge'] = JUDGE_OK
    result = go(quiet, judge=True)
    assert (result.promoted, result.held) == (0, 1)
    assert status_of_lesson(quiet.db, lid) == 'candidate'
    asked = quiet.llm.names().count('judge')
    again = go(quiet, judge=True)
    assert (again.promoted, again.held) == (0, 0)
    assert quiet.llm.names().count('judge') == asked


def test_a_rejected_row_holds_the_lesson(quiet: Env) -> None:
    lid = at_bar(quiet.db)
    quiet.llm.replies['judge'] = [
        {'contains': 'ask jd-0', 'reply': {'shows': False, 'says_everywhere': False, 'why': 'no'}},
        {'reply': JUDGE_OK},
    ]
    result = go(quiet, judge=True)
    assert (result.promoted, result.held) == (0, 1)
    assert status_of_lesson(quiet.db, lid) == 'candidate'


def test_limit_zero_still_runs_the_pass_and_the_command_prints_it(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    lid = at_bar(quiet.db)
    cli_env.config.write_text(
        f'judge = true\nllm_url = "{quiet.llm.url}"\nllm_model = "{MODEL}"\n'
        f'embed_url = "{quiet.emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    )
    capsys.readouterr()
    assert cli.main(['dream', '--limit', '0']) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[-1] == 'judged: 1 promoted, 0 held'
    assert status_of_lesson(quiet.db, lid) == 'live'
    assert cli.main(['dream', '--limit', '0']) == 0
    assert 'judged' not in capsys.readouterr().out


def test_the_command_prints_the_judged_line_when_the_run_fails(
    quiet: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    first = at_bar(quiet.db, 'FIRST rule')
    share(quiet.db, first, 'BOOM rule')
    quiet.llm.fail_when = 'BOOM rule'
    cli_env.config.write_text(
        f'judge = true\nllm_url = "{quiet.llm.url}"\nllm_model = "{MODEL}"\n'
        f'embed_url = "{quiet.emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    )
    capsys.readouterr()
    assert cli.main(['dream']) == 1
    out = capsys.readouterr()
    assert out.out.splitlines()[-1] == 'judged: 1 promoted, 0 held'
    assert out.err == 'bdongle dream: HTTP 500\n'


def test_a_reinforce_during_the_run_does_not_promote(env: Env) -> None:
    a, b, c = sessions_on(env.db, [('jr-1', X, 0), ('jr-2', X, 1), ('jr-3', X, 2)])
    lid = mk_lesson(env.db, RULE, scope=REPO_X, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'support')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    result = go(env, judge=True)
    assert result.reinforced >= 1
    assert (c, 'support') in evidence(env.db, lid)
    assert status_of_lesson(env.db, lid) == 'candidate'
    assert promote_events(env.db) == []
    assert 'judge' not in env.llm.names()
    again = go(env, judge=True)  # the next night's pass judges it
    assert again.promoted == 1
    assert status_of_lesson(env.db, lid) == 'live'


def test_the_pass_stops_at_until(quiet: Env) -> None:
    first = at_bar(quiet.db, 'FIRST rule')
    second = share(quiet.db, first, 'SECOND rule')
    reads: list[int] = []

    def clock() -> datetime:
        reads.append(1)
        return UNTIL - timedelta(minutes=1) if len(reads) <= 1 else UNTIL

    result = go(quiet, judge=True, until=UNTIL, clock=clock)
    assert (result.promoted, result.reflected, result.hit_until, result.status) == (1, 0, True, 'stopped')
    assert status_of_lesson(quiet.db, first) == 'live'
    assert status_of_lesson(quiet.db, second) == 'candidate'
    assert 'screen' not in quiet.llm.names()


def test_the_pass_waits_while_others_use_the_spark(quiet: Env) -> None:
    lid = at_bar(quiet.db)
    seen = iter([3, 2])
    slept: list[float] = []
    result = go(quiet, judge=True, busy=lambda: next(seen, 0), sleep=slept.append)
    assert slept == [dream.YIELD_SECONDS] * 2
    assert result.promoted == 1
    assert status_of_lesson(quiet.db, lid) == 'live'


def test_the_pass_stops_when_the_yield_wait_closes_the_window(quiet: Env) -> None:
    lid = at_bar(quiet.db)
    now = {'t': UNTIL - timedelta(minutes=1)}

    def sleep(seconds: float) -> None:
        now['t'] = UNTIL

    result = go(quiet, judge=True, until=UNTIL, busy=lambda: 5, sleep=sleep, clock=lambda: now['t'])
    assert (result.promoted, result.hit_until) == (0, True)
    assert status_of_lesson(quiet.db, lid) == 'candidate'
    assert quiet.llm.requests == []


def test_an_llm_error_that_is_not_a_bad_reply_fails_the_run(quiet: Env) -> None:
    lid = at_bar(quiet.db, 'BOOM rule')
    quiet.llm.fail_when = 'BOOM rule'
    with pytest.raises(dream.DreamFailed) as caught:
        go(quiet, judge=True)
    assert str(caught.value) == 'HTTP 500'
    assert status_of_lesson(quiet.db, lid) == 'candidate'
    assert runs(quiet.db)[0][0] == 'failed'
    assert 'screen' not in quiet.llm.names()


def test_a_bad_reply_leaves_the_lesson_waiting_and_the_run_goes_on(quiet: Env) -> None:
    bad = at_bar(quiet.db, 'BAD rule')
    good = share(quiet.db, bad, 'GOOD rule')
    quiet.llm.replies['judge'] = [{'contains': 'BAD rule', 'reply': JUDGE_BAD}, {'reply': JUDGE_OK}]
    result = go(quiet, judge=True)
    assert (result.status, result.promoted, result.held) == ('ok', 1, 0)
    assert status_of_lesson(quiet.db, bad) == 'candidate'
    assert status_of_lesson(quiet.db, good) == 'live'
    assert result.reflected == 3  # the episodes were still reflected
    assert result.episodes_failed == 0


def test_five_bad_judge_replies_in_a_row_fail_the_run(quiet: Env) -> None:
    first = at_bar(quiet.db, 'BAD rule 0')
    for i in range(1, 5):
        share(quiet.db, first, f'BAD rule {i}')
    quiet.llm.replies['judge'] = JUDGE_BAD
    with pytest.raises(dream.DreamFailed) as caught:
        go(quiet, judge=True)
    assert str(caught.value) == '5 bad replies in a row (last: bad response: invalid verdict)'


def test_a_good_outcome_resets_the_judge_bad_streak(quiet: Env) -> None:
    first = at_bar(quiet.db, 'BAD rule 0')
    for i in range(1, 4):
        share(quiet.db, first, f'BAD rule {i}')
    good = share(quiet.db, first, 'GOOD rule')
    for i in range(4, 8):
        share(quiet.db, first, f'BAD rule {i}')
    quiet.llm.replies['judge'] = [{'contains': 'BAD rule', 'reply': JUDGE_BAD}, {'reply': JUDGE_OK}]
    result = go(quiet, judge=True)
    assert result.status == 'ok'
    assert status_of_lesson(quiet.db, good) == 'live'


def test_with_the_judge_off_no_judge_request_is_ever_sent(quiet: Env) -> None:
    lid = at_bar(quiet.db)
    result = go(quiet)
    assert (result.promoted, result.held) == (0, 0)
    assert 'judge' not in quiet.llm.names()
    assert status_of_lesson(quiet.db, lid) == 'candidate'
