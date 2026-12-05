"""DR-03: `bdongle label score`, the reflector scored against the gold set. Synthetic episodes only."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from brain_dongle import cli, episodes, gold, reflect
from tests.conftest import CliEnv
from tests.episode_fixtures import mk_session, mk_turn
from tests.fakeembed import DIMS, FakeEmbed
from tests.fakellm import BODY_MARKER, FakeLLM

MODEL = 'fake-llm'


def vec(*head: float) -> list[float]:
    return [*head, *([0.0] * (DIMS - len(head)))]


def lesson_reply(lesson: str, kind: str = 'behavior') -> dict[str, Any]:
    return {
        'is_correction': True,
        'lesson': lesson,
        'kind': kind,
        'scope_type': 'global',
        'scope_value': '',
        'why': 'w',
    }


def replies(*asks: tuple[str, str, str]) -> dict[str, Any]:
    """Each (ask marker, reflected lesson, kind) is a pushback with a lesson; anything else screens as none."""
    return {
        'screen': [{'contains': ask, 'reply': {'signal': 'pushback', 'why': 'w'}} for ask, _, _ in asks],
        'lesson': [{'contains': ask, 'reply': lesson_reply(lesson, kind)} for ask, lesson, kind in asks],
    }


def seed(db: psycopg.Connection, ask: str) -> int:
    """One session with exactly one episode; returns its id."""
    s = mk_session(db, f'sess-{ask}')
    mk_turn(db, s, 0, 'user', ask)
    mk_turn(db, s, 1, 'assistant', f'final {ask}')
    episodes.build(db)
    row = db.execute('select id from episodes where session_id = %s', (s,)).fetchone()
    assert row is not None
    return row[0]


def score_cmd(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(['label', 'score', *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def point(cli_env: CliEnv, llm: FakeLLM | None, embed: FakeEmbed | None) -> None:
    text = ''
    if llm is not None:
        text += f'llm_url = "{llm.url}"\nllm_model = "{MODEL}"\n'
    if embed is not None:
        text += f'embed_url = "{embed.url}"\nembed_model = "fake-embed"\n'
    cli_env.config.write_text(text)


@pytest.fixture
def embedder() -> Iterator[FakeEmbed]:
    server = FakeEmbed(fixed={'GOLD-A': vec(1), 'REFL-A': vec(1)}).start()
    yield server
    server.stop()


def llm_with(*asks: tuple[str, str, str]) -> FakeLLM:
    return FakeLLM(replies=replies(*asks)).start()


def rows(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        'select model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared, lessons_matched, mean_similarity,'
        ' kind_right from reflector_scores order by id'
    ).fetchall()


def four(db: psycopg.Connection) -> dict[str, int]:
    ids = {name: seed(db, f'ASK-{name}') for name in 'ABCD'}
    gold.save(db, ids['A'], True, 'GOLD-A', 'behavior')
    gold.save(db, ids['B'], True, 'GOLD-B', 'preference')
    gold.save(db, ids['C'], False, None, None)
    gold.save(db, ids['D'], False, None, None)
    return ids


def test_four_cases(db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]):
    four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'), ('ASK-C', 'REFL-C', 'fact'))
    try:
        point(cli_env, llm, embedder)
        code, out, err = score_cmd(capsys)
        assert code == 0
        assert err == 'scoring 4 labeled episodes\n'
        lines = out.splitlines()
        assert lines[0] == f'reflector {MODEL} {reflect.PROMPT_VERSION}: 4 labeled'
        assert lines[1] == 'detection: precision 0.50 (1/2), recall 0.50 (1/2)'
        assert lines[2] == 'lessons: matched 1/1 (mean similarity 1.00), kind right 1/1'
        got = rows(db)
        assert len(got) == 1
        assert got[0][:9] == (MODEL, reflect.PROMPT_VERSION, 4, 1, 1, 1, 1, 1, 1)
        assert got[0][10] == 1
        assert abs(got[0][9] - 1.0) < 1e-6
        assert db.execute('select count(*) from reflections').fetchone() == (4,)
    finally:
        llm.stop()


def test_misses_blocks(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    ids = four(db)
    emb = FakeEmbed(fixed={'GOLD-A': vec(1), 'REFL-A': vec(1, 1, 1, 1)}).start()
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'), ('ASK-C', 'REFL-C', 'fact'))
    try:
        point(cli_env, llm, emb)
        code, out, _ = score_cmd(capsys, '--misses')
        assert code == 0
        assert 'lessons: matched 0/1 (mean similarity 0.50), kind right 1/1' in out
        assert f'mismatch episode {ids["A"]}\n  gold: GOLD-A\n  reflector: REFL-A\n  similarity 0.50\n' in out
        assert f'fn episode {ids["B"]}\n  gold: GOLD-B\n  reflector: -\n' in out
        assert f'fp episode {ids["C"]}\n  gold: -\n  reflector: REFL-C\n' in out
        assert f'episode {ids["D"]}' not in out
    finally:
        llm.stop()
        emb.stop()


def test_kind_differs(db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]):
    four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'workflow'))
    try:
        point(cli_env, llm, embedder)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'matched 1/1 (mean similarity 1.00), kind right 0/1' in out
        assert rows(db)[0][10] == 0
    finally:
        llm.stop()


def test_second_run_uses_stored_again_resends(
    db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]
):
    four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, embedder)
        assert score_cmd(capsys)[0] == 0
        sent = len(llm.requests)
        assert sent > 0
        assert score_cmd(capsys)[0] == 0
        assert len(llm.requests) == sent
        assert score_cmd(capsys, '--again')[0] == 0
        assert len(llm.requests) == 2 * sent
        assert len(rows(db)) == 3
    finally:
        llm.stop()


def test_no_embedder(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    ids = four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'), ('ASK-C', 'REFL-C', 'fact'))
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys, '--misses')
        assert code == 0
        assert 'lessons: kind right 1/1; match n/a (embedding not configured)' in out
        assert f'fn episode {ids["B"]}' in out
        assert f'fp episode {ids["C"]}' in out
        assert 'mismatch' not in out
        got = rows(db)[0]
        assert got[7] == 0
        assert got[9] is None
    finally:
        llm.stop()


def test_all_no_prints_dashes(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    gold.save(db, seed(db, 'ASK-X'), False, None, None)
    llm = llm_with()
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'detection: precision - (0/0), recall - (0/0)' in out
    finally:
        llm.stop()


def test_all_no_with_embedder_prints_dash_mean(
    db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]
):
    gold.save(db, seed(db, 'ASK-X'), False, None, None)
    llm = llm_with()
    try:
        point(cli_env, llm, embedder)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'lessons: matched 0/0 (mean similarity -), kind right 0/0' in out
    finally:
        llm.stop()


def test_no_labels(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    llm = llm_with()
    try:
        point(cli_env, llm, None)
        code, out, err = score_cmd(capsys)
        assert (code, out) == (1, '')
        assert 'bdongle label: no labels yet' in err
        assert rows(db) == []
    finally:
        llm.stop()


def test_deleted_episode_is_skipped(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    ids = four(db)
    gold.save(db, 99999, True, 'GONE', 'fact')  # no foreign key: the label outlives a missing episode
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, None)
        code, out, err = score_cmd(capsys)
        assert code == 0
        assert err == 'scoring 4 labeled episodes\n'
        assert f'reflector fake-llm {reflect.PROMPT_VERSION}: 4 labeled' in out
        db.execute('delete from episodes where id = %s', (ids['D'],))
        _, out, err = score_cmd(capsys)
        assert err == 'scoring 3 labeled episodes\n'
        assert ': 3 labeled' in out
    finally:
        llm.stop()


def test_all_labeled_episodes_deleted(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    gold.save(db, 99998, True, 'GONE', 'fact')
    llm = llm_with()
    try:
        point(cli_env, llm, None)
        code, _, err = score_cmd(capsys)
        assert code == 1
        assert 'bdongle label: no labels yet' in err
        assert rows(db) == []
    finally:
        llm.stop()


def test_llm_500(db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]):
    four(db)
    llm = FakeLLM(mode='500').start()
    try:
        point(cli_env, llm, embedder)
        code, out, err = score_cmd(capsys)
        assert code == 1
        assert 'bdongle label: HTTP 500' in err
        assert BODY_MARKER not in out + err
        assert rows(db) == []
    finally:
        llm.stop()


def test_embedder_500(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    four(db)
    emb = FakeEmbed(mode='500').start()
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, emb)
        code, _, err = score_cmd(capsys)
        assert code == 1
        assert 'bdongle label: HTTP 500' in err
        assert rows(db) == []
    finally:
        llm.stop()
        emb.stop()


def test_not_configured(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    gold.save(db, seed(db, 'ASK-X'), False, None, None)
    cli_env.config.write_text('')
    code, _, err = score_cmd(capsys)
    assert code == 1
    assert 'bdongle label: llm_url and llm_model are not configured' in err


def test_history_empty_needs_no_config(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    cli_env.config.write_text('')
    code, out, _ = score_cmd(capsys, '--history')
    assert (code, out) == (0, 'no scores yet\n')


def test_threshold_is_inclusive(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    four(db)
    emb = FakeEmbed(fixed={'GOLD-A': vec(1), 'REFL-A': vec(3, 2, 1, 1, 1)}).start()
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, emb)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'matched 1/1 (mean similarity 0.75)' in out
    finally:
        llm.stop()
        emb.stop()


def test_zero_vector_does_not_match(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    four(db)
    emb = FakeEmbed(fixed={'GOLD-A': vec(0), 'REFL-A': vec(1)}).start()
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, emb)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'matched 0/1 (mean similarity 0.00)' in out
    finally:
        llm.stop()
        emb.stop()


def test_history_after_two_runs(
    db: psycopg.Connection, cli_env: CliEnv, embedder: FakeEmbed, capsys: pytest.CaptureFixture[str]
):
    ids = four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'), ('ASK-C', 'REFL-C', 'fact'))
    try:
        point(cli_env, llm, embedder)
        assert score_cmd(capsys)[0] == 0
        gold.save(db, ids['D'], True, 'GOLD-D', 'fact')
        assert score_cmd(capsys)[0] == 0
        # Pin the times: the first run is 23:30 UTC; the second is 01:05 at +02:00, which is 23:05 UTC the same day.
        db.execute(
            "update reflector_scores set at = '2026-12-01 23:30:00+00' where id = (select min(id) from reflector_scores)"
        )
        db.execute(
            "update reflector_scores set at = '2026-12-02 01:05:00+02' where id = (select max(id) from reflector_scores)"
        )
        llm_sent, emb_sent = len(llm.requests), len(embedder.requests)
        code, out, _ = score_cmd(capsys, '--history')
        assert code == 0
        assert out.splitlines() == [
            f'2026-12-01 23:30 fake-llm {reflect.PROMPT_VERSION} n=4 P=0.50 R=0.50 match=1/1 kind=1/1',
            f'2026-12-01 23:05 fake-llm {reflect.PROMPT_VERSION} n=4 P=0.50 R=0.33 match=1/1 kind=1/1',
        ]
        assert (len(llm.requests), len(embedder.requests)) == (llm_sent, emb_sent)
    finally:
        llm.stop()


def test_history_ties_break_by_id(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    cli_env.config.write_text('')
    for n in (1, 2):
        db.execute(
            'insert into reflector_scores (at, model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared,'
            " lessons_matched, mean_similarity, kind_right) values ('2026-12-01 10:00+00', 'm', 'r1', %s, 0, 0, 0, %s,"
            ' 0, 0, null, 0)',
            (n, n),
        )
    code, out, _ = score_cmd(capsys, '--history')
    assert code == 0
    assert out.splitlines() == [
        '2026-12-01 10:00 m r1 n=2 P=- R=- match=0/0 kind=0/0',
        '2026-12-01 10:00 m r1 n=1 P=- R=- match=0/0 kind=0/0',
    ]


def test_history_is_utc_whatever_the_session_timezone(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    cli_env.config.write_text('')
    db.execute(
        'insert into reflector_scores (at, model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared,'
        " lessons_matched, mean_similarity, kind_right) values ('2026-12-01 23:30+00', 'm', 'r1', 1, 0, 0, 0, 1,"
        ' 0, 0, null, 0)'
    )
    monkeypatch.setenv('PGTZ', 'Europe/Berlin')
    code, out, _ = score_cmd(capsys, '--history')
    assert code == 0
    assert out.splitlines() == ['2026-12-01 23:30 m r1 n=1 P=- R=- match=0/0 kind=0/0']


def test_episode_vanishing_mid_run_is_left_out(
    db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    ids = four(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    real_load = reflect.load

    def load(conn: psycopg.Connection, episode_id: int) -> reflect.Context | None:
        return None if episode_id == ids['B'] else real_load(conn, episode_id)

    monkeypatch.setattr(reflect, 'load', load)
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert f'reflector fake-llm {reflect.PROMPT_VERSION}: 3 labeled' in out
        assert 'recall 1.00 (1/1)' in out  # B is neither a false negative nor counted
        got = rows(db)[0]
        assert got[2:7] == (3, 1, 0, 0, 2)
    finally:
        llm.stop()


# --- DR-11: one bad model reply is one error, not the end of the run ---


def three(db: psycopg.Connection) -> dict[str, int]:
    ids = {name: seed(db, f'ASK-{name}') for name in 'ABC'}
    gold.save(db, ids['A'], True, 'GOLD-A', 'behavior')
    gold.save(db, ids['B'], True, 'GOLD-B', 'preference')
    gold.save(db, ids['C'], False, None, None)
    return ids


def cut_llm(marker: str = 'ASK-B') -> FakeLLM:
    return FakeLLM(replies=replies(('ASK-A', 'REFL-A', 'behavior')), cut_when=marker).start()


def score_errors(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute('select labeled, tp, fp, fn, tn, errors from reflector_scores order by id').fetchall()


def attempts(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute('select episode_id, attempts, last_error from reflect_failures order by episode_id').fetchall()


def test_one_cut_off_label_is_an_error_and_the_rest_are_scored(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
):
    ids = three(db)
    gold.save(db, ids['B'], True, 'GOLD-B', 'preference', pushback=True)  # an error is no pushback miss
    llm = cut_llm()
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys, '--misses')
        assert code == 0
        lines = out.splitlines()
        assert lines[0] == f'reflector {MODEL} {reflect.PROMPT_VERSION}: 2 labeled'
        assert lines[1] == 'detection: precision 1.00 (1/1), recall 1.00 (1/1)'
        assert lines[2] == 'errors 1 (bad replies)'
        assert f'error episode {ids["B"]}: bad response: cut off' in out
        assert score_errors(db) == [(2, 1, 0, 0, 1, 1)]
        assert db.execute('select pushback_fn from reflector_scores').fetchall() == [(0,)]
        assert attempts(db) == [(ids['B'], 1, 'bad response: cut off')]
    finally:
        llm.stop()


def test_no_errors_line_without_errors(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]):
    three(db)
    llm = llm_with(('ASK-A', 'REFL-A', 'behavior'))
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys, '--misses')
        assert code == 0
        assert 'errors' not in out
        assert 'error episode' not in out
    finally:
        llm.stop()


def test_a_label_at_max_attempts_is_not_sent_again_unless_again(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
):
    ids = three(db)
    llm = cut_llm()
    try:
        point(cli_env, llm, None)
        assert score_cmd(capsys)[0] == 0
        assert score_cmd(capsys)[0] == 0
        assert attempts(db) == [(ids['B'], 2, 'bad response: cut off')]
        sent = len(llm.requests)
        code, out, _ = score_cmd(capsys, '--misses')
        assert code == 0
        assert len(llm.requests) == sent
        assert 'errors 1 (bad replies)' in out
        assert f'error episode {ids["B"]}: bad response: cut off' in out
        assert score_errors(db)[-1] == (2, 1, 0, 0, 1, 1)
        llm.cut_when = None
        assert score_cmd(capsys, '--again')[0] == 0
        assert len(llm.requests) > sent
    finally:
        llm.stop()


def test_a_stored_reflection_wins_over_a_failure_row(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
):
    ids = three(db)
    db.execute(
        'insert into reflect_failures (episode_id, model, prompt_version, attempts, last_error)'
        " values (%s, %s, %s, 2, 'bad response: cut off')",
        (ids['B'], MODEL, reflect.PROMPT_VERSION),
    )
    stored = reflect.Reflection(
        ids['B'], MODEL, reflect.PROMPT_VERSION, 'pushback', True, 'REFL-B', 'fact', 'global', None, 'w'
    )
    reflect.save(db, stored)
    llm = cut_llm()
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        assert 'errors' not in out
        assert score_errors(db) == [(3, 2, 0, 0, 1, 0)]
        assert not any('ASK-B' in str(r) for r in llm.requests)
    finally:
        llm.stop()


def test_an_http_500_for_one_label_still_aborts(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
):
    three(db)
    llm = FakeLLM(replies=replies(('ASK-A', 'REFL-A', 'behavior')), fail_when='ASK-B').start()
    try:
        point(cli_env, llm, None)
        code, out, err = score_cmd(capsys)
        assert code == 1
        assert 'bdongle label: HTTP 500' in err
        assert BODY_MARKER not in out + err
        assert rows(db) == []
        assert attempts(db) == []
    finally:
        llm.stop()


def test_pushback_line_and_stored_counts(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = {name: seed(db, f'ASK-{name}') for name in 'ABCDE'}
    gold.save(db, ids['A'], True, 'GOLD-A', 'behavior', pushback=True)  # reflector: pushback lesson -> pushback tp
    gold.save(db, ids['B'], True, 'GOLD-B', 'behavior', pushback=True)  # reflector: remember lesson -> pushback fn
    gold.save(db, ids['C'], True, 'GOLD-C', 'behavior')  # reflector: pushback lesson -> pushback fp, detection tp
    gold.save(db, ids['D'], False, None, None)  # reflector: remember lesson -> detection fp only
    gold.save(db, ids['E'], True, 'GOLD-E', 'behavior', pushback=True)  # reflector: none -> pushback fn, detection fn
    both = {
        'screen': [
            {'contains': 'ASK-A', 'reply': {'signal': 'pushback', 'why': 'w'}},
            {'contains': 'ASK-B', 'reply': {'signal': 'remember', 'why': 'w'}},
            {'contains': 'ASK-C', 'reply': {'signal': 'pushback', 'why': 'w'}},
            {'contains': 'ASK-D', 'reply': {'signal': 'remember', 'why': 'w'}},
        ],
        'lesson': lesson_reply('REFL'),
    }
    llm = FakeLLM(replies=both).start()
    try:
        point(cli_env, llm, None)
        code, out, _ = score_cmd(capsys)
        assert code == 0
        lines = out.splitlines()
        assert 'detection: precision 0.75 (3/4), recall 0.75 (3/4)' in lines
        assert 'pushback: precision 0.50 (1/2), recall 0.33 (1/3)' in lines
        stored = db.execute('select tp, fp, fn, tn, pushback_tp, pushback_fp, pushback_fn from reflector_scores')
        assert stored.fetchall() == [(3, 1, 1, 0, 1, 1, 2)]
    finally:
        llm.stop()
