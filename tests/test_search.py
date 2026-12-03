import ast
import math
import time
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli, embed, episodes, search
from tests.conftest import CliEnv
from tests.episode_fixtures import at, mk_call, mk_session, mk_turn
from tests.fakeembed import FakeEmbed

NO_HITS = 'no episodes match\n'


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(['search', *argv])
    return code, capsys.readouterr().out


def texts(out: str) -> list[str]:
    return [line.split(' [text] ', 1)[1] for line in out.splitlines()]


def simple(db: psycopg.Connection, sid: str, ask: str, *, output: str | None = None, **kw) -> int:
    s = mk_session(db, sid, **kw)
    mk_turn(db, s, 0, 'user', ask)
    reply = mk_turn(db, s, 1, 'assistant', 'done')
    if output is not None:
        mk_call(db, reply, output=output, call_input={'command': 'ls'})
    return s


def test_tool_output_exact_string_and_phrase(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    simple(db, 'sess-a', 'rebuild the box', output='error: ENOSPC: no space left on device')
    simple(db, 'sess-b', 'write docs', output='all fine')
    episodes.build(db)
    code, out = run(capsys, 'ENOSPC')
    assert code == 0
    assert texts(out) == ['rebuild the box']
    assert ' 2t 1c [text] rebuild the box' in out
    assert texts(run(capsys, '"no space left"')[1]) == ['rebuild the box']


def test_ask_outranks_tool_output(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    simple(db, 'sess-ask', 'investigate the quokka problem')
    s = simple(db, 'sess-out', 'something unrelated', output='quokka quokka')
    db.execute('update turns set ts = %s where session_id = %s', (at(500), s))
    episodes.build(db)
    assert texts(run(capsys, 'quokka')[1]) == ['investigate the quokka problem', 'something unrelated']


def test_subagent_turn_hits_parent(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    s = simple(db, 'sess-par', 'parent ask')
    sub = mk_session(db, 'sess-par/agent-1', parent=s, started=at(1))
    mk_turn(db, sub, 0, 'user', 'delegated pangolin hunt')
    episodes.build(db)
    assert texts(run(capsys, 'pangolin')[1]) == ['parent ask']


def test_dense_text_is_cut(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    dense = 'zebrafirst ' + ' '.join(str(n) for n in range(1, 300001)) + ' zebralast'
    assert len(dense) > 1_900_000
    ask = ' '.join(f'a{n}' for n in range(12000))
    final = ' '.join(f'f{n}' for n in range(12000))
    assert len(ask) > 60000 and len(final) > 60000
    s = mk_session(db, 'sess-dense')
    mk_turn(db, s, 0, 'user', ask)
    reply = mk_turn(db, s, 1, 'assistant', final)
    mk_call(db, reply, output=dense)
    episodes.build(db)
    assert db.execute('select search is not null from episodes').fetchone() == (True,)
    assert len(texts(run(capsys, 'zebrafirst')[1])) == 1
    assert run(capsys, 'zebralast') == (0, NO_HITS)


def test_filters(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    s1 = simple(db, 'sess-old', 'okapi old', cwd='/home/ryan/code/Widget')
    db.execute("update turns set ts = '2026-11-30T23:30:00Z' where session_id = %s", (s1,))
    db.execute("update sessions set started_at = '2026-11-30T23:00:00Z' where id = %s", (s1,))
    s2 = simple(db, 'sess-new', 'okapi new', cwd='/home/ryan/code/other')
    mk_turn(db, s2, 2, 'assistant', 'hm', interrupted=True)
    episodes.build(db)
    assert texts(run(capsys, 'okapi')[1]) == ['okapi new', 'okapi old']
    assert texts(run(capsys, 'okapi', '--project', 'WIDGET')[1]) == ['okapi old']
    assert texts(run(capsys, 'okapi', '--since', '2026-12-01')[1]) == ['okapi new']
    assert texts(run(capsys, 'okapi', '--corrected')[1]) == ['okapi new']
    assert texts(run(capsys, 'okapi', '--limit', '1')[1]) == ['okapi new']


def test_no_hits_stop_word_and_limit_zero(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    simple(db, 'sess-a', 'the quick fox')
    episodes.build(db)
    assert run(capsys, 'kubernetes') == (0, NO_HITS)
    assert run(capsys, 'the') == (0, NO_HITS)
    assert run(capsys, 'fox', '--limit', '0') == (0, '')


@pytest.mark.parametrize('query', ['', '   '])
def test_blank_query_is_a_usage_error(
    query: str, db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc:
        run(capsys, query)
    assert exc.value.code == 2


def test_output_is_cleaned(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    simple(db, 'sess-a', 'red \x1b[31mmarmot\x1b[0m\x07 line\nbreak')
    episodes.build(db)
    code, out = run(capsys, 'marmot')
    assert code == 0
    assert '\x1b' not in out and '\x07' not in out
    assert len(out.splitlines()) == 1


def test_null_call_parts_and_null_final_text(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = mk_session(db, 'sess-nulls')
    mk_turn(db, s, 0, 'user', 'axolotl ask')
    reply = mk_turn(db, s, 1, 'assistant', None)
    mk_call(db, reply)
    s2 = mk_session(db, 'sess-nofinal')
    mk_turn(db, s2, 0, 'user', 'gecko ask')
    episodes.build(db)
    assert db.execute('select count(*) from episodes where search is null').fetchone() == (0,)
    assert db.execute('select final_text from episodes where ask_text = %s', ('gecko ask',)).fetchone() == (None,)
    assert texts(run(capsys, 'axolotl')[1]) == ['axolotl ask']
    assert texts(run(capsys, 'gecko')[1]) == ['gecko ask']


def test_rebuild_fills_search_for_earlier_episodes(db: psycopg.Connection) -> None:
    simple(db, 'sess-a', 'old ask')
    episodes.build(db)
    db.execute('update episodes set search = null')
    episodes.build(db)  # unchanged sessions are skipped
    assert db.execute('select count(*) from episodes where search is null').fetchone() == (1,)
    episodes.build(db, rebuild=True)
    assert db.execute('select count(*) from episodes where search is null').fetchone() == (0,)


def test_output_cleaned_with_escape_apart_from_word(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    simple(db, 'sess-a', '\x1b[31m red marmot \x1b[0m\x07')
    episodes.build(db)
    code, out = run(capsys, 'marmot')
    assert code == 0
    assert len(out.splitlines()) == 1
    assert 'marmot' in out
    assert '\x1b' not in out and '\x07' not in out


def test_subagent_tool_call_output_hits_parent(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = simple(db, 'sess-par', 'parent ask')
    sub = mk_session(db, 'sess-par/agent-1', parent=s, started=at(1))
    mk_turn(db, sub, 0, 'user', 'delegated work')
    reply = mk_turn(db, sub, 1, 'assistant', 'ok')
    mk_call(db, reply, output='fatal: wombat exploded', call_input={'command': 'ls'})
    episodes.build(db)
    assert texts(run(capsys, 'wombat')[1]) == ['parent ask']


@pytest.mark.parametrize('query', ['', '   '])
def test_blank_query_message(
    query: str, db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    capsys.readouterr()
    with pytest.raises(SystemExit):
        cli.main(['search', query])
    assert 'the query is empty' in capsys.readouterr().err


def test_seams() -> None:
    from brain_dongle import search
    from brain_dongle.episodes import EpisodeRow

    assert search.Hit.__name__ == 'Hit' and EpisodeRow.__name__ == 'EpisodeRow'
    tree = ast.parse(Path(search.__file__ or '').read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or '').startswith('brain_dongle.commands')
            assert not (node.module == 'brain_dongle' and any(a.name == 'commands' for a in node.names))
        if isinstance(node, ast.Import):
            assert not any(a.name.startswith('brain_dongle.commands') for a in node.names)


# --- hybrid search (EP-04) ---

MODEL = 'qwen-test'
UNAVAILABLE = 'bdongle search: vector search unavailable: '
NO_FILTERS = episodes.Filters(None, None, False)


def vec(angle: float) -> list[float]:
    """A 2048-float vector in the plane of the first two axes; cosine distance to vec(0) is 1 - cos(angle)."""
    return [math.cos(angle), math.sin(angle)] + [0.0] * 2046


QUERY_VEC = vec(0.0)


def query_key(q: str) -> str:
    return 'Instruct: Given a search query, retrieve past work episodes that answer it\nQuery: ' + q


def put_vec(db: psycopg.Connection, session: int, vector: list[float], model: str = MODEL) -> None:
    sha = f'doc-{session}-{model}'
    db.execute(
        'insert into embeddings (text_sha256, model, embedding) values (%s, %s, %s::public.halfvec)',
        (sha, model, embed.halfvec_literal(vector)),
    )
    db.execute('update episodes set embed_sha256 = %s where session_id = %s', (sha, session))


def configure(cli_env: CliEnv, url: str) -> None:
    cli_env.config.write_text(f'embed_url = "{url}"\nembed_model = "{MODEL}"\n')


@pytest.fixture
def fake() -> Iterator[FakeEmbed]:
    server = FakeEmbed(fixed={query_key(q): QUERY_VEC for q in ('quokka', 'zebra', 'okapi')}).start()
    yield server
    server.stop()


def hybrid_run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(['search', *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def marked(out: str) -> list[tuple[str, str]]:
    """(marker, ask) per line, for lines shaped `... [marker] ask`."""
    found = []
    for line in out.splitlines():
        head, ask = line.split('] ', 1)
        found.append((head.rsplit('[', 1)[1], ask))
    return found


def test_vector_only_episode_is_returned_marked_vec(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    s = simple(db, 'sess-vec', 'alpha beta gamma')
    simple(db, 'sess-none', 'delta epsilon')
    episodes.build(db)
    put_vec(db, s, QUERY_VEC)
    configure(cli_env, fake.url)
    code, out, err = hybrid_run(capsys, 'zebra')
    assert (code, err) == (0, '')
    assert marked(out) == [('vec', 'alpha beta gamma')]


def test_text_vec_and_both_markers_both_first(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    simple(db, 'sess-text', 'quokka only words', started=at(100))
    both = simple(db, 'sess-both', 'quokka and vector', started=at(0))
    episodes.build(db)
    put_vec(db, both, QUERY_VEC)
    configure(cli_env, fake.url)
    code, out, _ = hybrid_run(capsys, 'quokka')
    assert code == 0
    assert marked(out) == [('both', 'quokka and vector'), ('text', 'quokka only words')]


def test_rrf_order_b_a_c(db: psycopg.Connection, fake: FakeEmbed) -> None:
    # Text order A then B (A newer, equal rank); vec order B then C; A has no embedding.
    a = simple(db, 'sess-a', 'quokka', started=at(10))
    b = simple(db, 'sess-b', 'quokka', started=at(5))
    c = simple(db, 'sess-c', 'plain', started=at(1))
    db.execute("update turns set ts = ts + interval '10 minutes' where session_id = %s", (a,))
    episodes.build(db)
    put_vec(db, b, vec(0.1))
    put_vec(db, c, vec(0.5))
    ids = {r[0]: r[1] for r in db.execute('select session_id, id from episodes').fetchall()}
    hits = search.hybrid(db, 'quokka', NO_FILTERS, 10, embed.Embedder(fake.url, MODEL), MODEL)
    assert [h.row.id for h in hits] == [ids[b], ids[a], ids[c]]
    assert [h.side for h in hits] == ['both', 'text', 'vec']
    assert hits[0].rank == pytest.approx(1 / 62 + 1 / 61)
    assert hits[1].rank == pytest.approx(1 / 61)
    assert hits[2].rank == pytest.approx(1 / 62)


def test_vector_search_rank_is_cosine_distance(db: psycopg.Connection) -> None:
    near = simple(db, 'sess-near', 'one')
    far = simple(db, 'sess-far', 'two')
    episodes.build(db)
    put_vec(db, near, QUERY_VEC)
    put_vec(db, far, vec(math.pi / 2))
    hits = search.vector_search(db, QUERY_VEC, MODEL, NO_FILTERS, 10)
    assert [h.row.ask_text for h in hits] == ['one', 'two']
    assert [h.side for h in hits] == ['vec', 'vec']
    assert hits[0].rank == pytest.approx(0.0, abs=1e-3)
    assert hits[1].rank == pytest.approx(1.0, abs=1e-3)


def test_each_side_takes_fifty_whatever_the_limit(db: psycopg.Connection, fake: FakeEmbed) -> None:
    sessions = [simple(db, f'sess-{i}', f'filler {i}', started=at(i)) for i in range(55)]
    episodes.build(db)
    for i, s in enumerate(sessions):
        put_vec(db, s, vec(0.001 * i))
    hits = search.hybrid(db, 'nomatch', NO_FILTERS, 100, embed.Embedder(fake.url, MODEL), MODEL)
    assert len(hits) == 50


def filter_world(db: psycopg.Connection) -> None:
    """Four episodes, every one with the query vector: text+vec in two, vec only in two."""
    s1 = simple(db, 'sess-old', 'okapi old', cwd='/home/ryan/code/Widget')
    db.execute("update turns set ts = '2026-11-30T23:30:00Z' where session_id = %s", (s1,))
    db.execute("update sessions set started_at = '2026-11-30T23:00:00Z' where id = %s", (s1,))
    s2 = simple(db, 'sess-new', 'okapi new', cwd='/home/ryan/code/other')
    mk_turn(db, s2, 2, 'assistant', 'hm', interrupted=True)
    s3 = simple(db, 'sess-vw', 'plain widget', cwd='/home/ryan/code/Widget', started=at(3))
    db.execute("update turns set ts = '2026-11-30T22:30:00Z' where session_id = %s", (s3,))
    db.execute("update sessions set started_at = '2026-11-30T22:00:00Z' where id = %s", (s3,))
    s4 = simple(db, 'sess-vo', 'plain other', cwd='/home/ryan/code/other', started=at(4))
    mk_turn(db, s4, 2, 'assistant', 'hm', interrupted=True)
    episodes.build(db)
    for s in (s1, s2, s3, s4):
        put_vec(db, s, QUERY_VEC)


@pytest.mark.parametrize(
    ('argv', 'expected'),
    [
        ((), {'okapi old', 'okapi new', 'plain widget', 'plain other'}),
        (('--project', 'WIDGET'), {'okapi old', 'plain widget'}),
        (('--since', '2026-12-01'), {'okapi new', 'plain other'}),
        (('--corrected',), {'okapi new', 'plain other'}),
    ],
)
def test_filters_apply_to_both_sides(
    argv: tuple[str, ...],
    expected: set[str],
    db: psycopg.Connection,
    cli_env: CliEnv,
    fake: FakeEmbed,
    capsys: pytest.CaptureFixture[str],
) -> None:
    filter_world(db)
    configure(cli_env, fake.url)
    code, out, err = hybrid_run(capsys, 'okapi', *argv)
    assert (code, err) == (0, '')
    assert {ask for _, ask in marked(out)} == expected
    assert {m for m, a in marked(out) if a.startswith('okapi')} == {'both'}
    assert {m for m, a in marked(out) if a.startswith('plain')} <= {'vec'}


def test_limit_cuts_the_fused_list(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    filter_world(db)
    configure(cli_env, fake.url)
    full = hybrid_run(capsys, 'okapi')[1].splitlines()
    assert len(full) >= 3
    code, out, _ = hybrid_run(capsys, 'okapi', '--limit', '2')
    assert code == 0
    assert out.splitlines() == full[:2]


def test_episode_without_embedding_for_the_model_is_text_only(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    s = simple(db, 'sess-other-model', 'quokka elsewhere')
    episodes.build(db)
    put_vec(db, s, QUERY_VEC, model='some-other-model')
    configure(cli_env, fake.url)
    code, out, err = hybrid_run(capsys, 'quokka')
    assert (code, err) == (0, '')
    assert marked(out) == [('text', 'quokka elsewhere')]
    assert search.vector_search(db, QUERY_VEC, MODEL, NO_FILTERS, 10) == []


def text_world(db: psycopg.Connection) -> None:
    simple(db, 'sess-t', 'quokka words')
    episodes.build(db)


def test_embedder_refused(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    server = FakeEmbed().start()
    url = server.url
    server.stop()
    text_world(db)
    configure(cli_env, url)
    code, out, err = hybrid_run(capsys, 'quokka')
    assert code == 0
    assert err == UNAVAILABLE + 'ConnectionRefusedError; text results only\n'
    assert marked(out) == [('text', 'quokka words')]


def test_embedder_http_500(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    server = FakeEmbed(mode='500').start()
    try:
        text_world(db)
        configure(cli_env, server.url)
        code, out, err = hybrid_run(capsys, 'quokka')
    finally:
        server.stop()
    assert code == 0
    assert err == UNAVAILABLE + 'HTTP 500; text results only\n'
    assert 'FAKE-BODY-MUST-NOT-LEAK' not in out + err
    assert marked(out) == [('text', 'quokka words')]


def test_embedder_hang_falls_back_with_timeout_ten(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[float] = []
    real = embed.Embedder

    def recording(url: str, model: str, timeout: float = 120) -> embed.Embedder:
        seen.append(timeout)
        return real(url, model, timeout=1)

    monkeypatch.setattr(embed, 'Embedder', recording)
    monkeypatch.setattr('brain_dongle.commands.search.Embedder', recording, raising=False)
    server = FakeEmbed(mode='hang').start()
    try:
        text_world(db)
        configure(cli_env, server.url)
        started = time.monotonic()
        code, out, err = hybrid_run(capsys, 'quokka')
        elapsed = time.monotonic() - started
    finally:
        server.stop()
    assert seen == [10]
    assert elapsed < 10
    assert code == 0
    assert err == UNAVAILABLE + 'TimeoutError; text results only\n'
    assert marked(out) == [('text', 'quokka words')]


def test_not_configured_falls_back(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    text_world(db)
    code, out, err = hybrid_run(capsys, 'quokka')
    assert code == 0
    assert err == UNAVAILABLE + 'not configured; text results only\n'
    assert marked(out) == [('text', 'quokka words')]


def test_text_only_configured_makes_no_request(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    text_world(db)
    configure(cli_env, fake.url)
    before = len(fake.requests)
    code, out, err = hybrid_run(capsys, 'quokka', '--text-only')
    assert (code, err) == (0, '')
    assert len(fake.requests) == before
    assert marked(out) == [('text', 'quokka words')]


def test_text_only_not_configured_is_silent(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    text_world(db)
    code, out, err = hybrid_run(capsys, 'quokka', '--text-only')
    assert (code, err) == (0, '')
    assert marked(out) == [('text', 'quokka words')]


def test_query_is_sent_with_the_instruction(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    text_world(db)
    configure(cli_env, fake.url)
    assert hybrid_run(capsys, 'quokka')[0] == 0
    assert len(fake.inputs) == 1
    assert fake.inputs[0].startswith('Instruct: ')
    assert fake.inputs[0].endswith('\nQuery: quokka')
    assert fake.requests[0]['model'] == MODEL


def pin(db: psycopg.Connection, session: int, started: object) -> None:
    db.execute('update episodes set started_at = %s where session_id = %s', (started, session))


def test_fused_ties_newest_first_then_higher_id(db: psycopg.Connection, fake: FakeEmbed) -> None:
    t1 = simple(db, 'sess-t1', 'quokka', started=at(100))
    t2 = simple(db, 'sess-t2', 'quokka', started=at(50))
    v1 = simple(db, 'sess-v1', 'plain one', started=at(10))
    v2 = simple(db, 'sess-v2', 'plain two', started=at(50))
    episodes.build(db)
    for s, minutes in ((t1, 100), (t2, 50), (v1, 10), (v2, 50)):
        pin(db, s, at(minutes))
    put_vec(db, v1, vec(0.1))
    put_vec(db, v2, vec(0.2))
    ids = {r[0]: r[1] for r in db.execute('select session_id, id from episodes').fetchall()}
    assert ids[v2] > ids[t2]
    embedder = embed.Embedder(fake.url, MODEL)
    hits = search.hybrid(db, 'quokka', NO_FILTERS, 10, embedder, MODEL)
    # T1 and V1 tie at 1/61 (newer first); T2 and V2 tie at 1/62 with equal started_at (higher id first).
    assert [h.row.id for h in hits] == [ids[t1], ids[v1], ids[v2], ids[t2]]
    assert hits[0].rank == pytest.approx(hits[1].rank)
    assert hits[2].rank == pytest.approx(hits[3].rank)


def test_fused_tie_with_null_started_at_sorts_last(db: psycopg.Connection, fake: FakeEmbed) -> None:
    n = simple(db, 'sess-null', 'quokka', started=at(1))
    v = simple(db, 'sess-vec', 'plain', started=at(1))
    episodes.build(db)
    pin(db, n, None)
    pin(db, v, at(1))
    put_vec(db, v, vec(0.1))
    ids = {r[0]: r[1] for r in db.execute('select session_id, id from episodes').fetchall()}
    hits = search.hybrid(db, 'quokka', NO_FILTERS, 10, embed.Embedder(fake.url, MODEL), MODEL)
    assert [h.row.id for h in hits] == [ids[v], ids[n]]
    assert hits[0].rank == pytest.approx(hits[1].rank)


def test_limit_zero_skips_the_embedder(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    text_world(db)
    configure(cli_env, fake.url)
    assert hybrid_run(capsys, 'quokka', '--limit', '0') == (0, '', '')
    assert len(fake.requests) == 0
