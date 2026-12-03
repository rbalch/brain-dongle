import functools
from collections.abc import Iterator
from typing import LiteralString

import psycopg
import pytest

from brain_dongle import cli, embed, episodes
from tests.conftest import CliEnv
from tests.episode_fixtures import mk_session, mk_turn
from tests.fakeembed import BODY_MARKER, FakeEmbed

MODEL = 'fake-embed'


@pytest.fixture
def fake() -> Iterator[FakeEmbed]:
    server = FakeEmbed().start()
    yield server
    server.stop()


def configure(cli_env: CliEnv, url: str, model: str = MODEL) -> None:
    cli_env.config.write_text(f'embed_url = "{url}"\nembed_model = "{model}"\n')


def seed(db: psycopg.Connection, texts: list[tuple[str, str]]) -> None:
    """One session per (ask, final) pair, then build episodes."""
    for i, (ask, final) in enumerate(texts):
        s = mk_session(db, f'sess-{i}-{ask}')
        mk_turn(db, s, 0, 'user', ask)
        mk_turn(db, s, 1, 'assistant', final)
    episodes.build(db)


def distinct(n: int) -> list[tuple[str, str]]:
    return [(f'ask number {i}', f'final number {i}') for i in range(n)]


def embed_cmd(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(['embed', *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def count(db: psycopg.Connection, query: LiteralString) -> int:
    row = db.execute(query).fetchone()
    assert row is not None
    return row[0]


def test_embeds_three_episodes(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(3))
    configure(cli_env, fake.url)
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 3, cached 0, left 0'
    assert count(db, 'select count(*) from embeddings') == 3
    assert count(db, 'select count(*) from episodes where embed_sha256 is not null') == 3
    assert fake.requests
    for request in fake.requests:
        assert request['model'] == MODEL
        assert request['dimensions'] == 2048
        assert request['truncate_prompt_tokens'] == 8192


def test_second_run_makes_no_request(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(3))
    configure(cli_env, fake.url)
    assert embed_cmd(capsys)[0] == 0
    sent = len(fake.requests)
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 0, cached 0, left 0'
    assert len(fake.requests) == sent


def test_identical_text_is_one_row_and_counted_cached(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, [('same ask', 'same final'), ('same ask', 'same final')])
    assert count(db, 'select count(*) from episodes') == 2
    configure(cli_env, fake.url)
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 1, cached 1, left 0'
    assert count(db, 'select count(*) from embeddings') == 1
    assert count(db, 'select count(*) from episodes where embed_sha256 is not null') == 2
    assert sum(len(r['input']) for r in fake.requests) == 1


def test_changed_final_text_is_re_embedded_and_old_row_stays(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(2))
    configure(cli_env, fake.url)
    assert embed_cmd(capsys)[0] == 0
    db.execute("update episodes set final_text = 'a different final' where ask_text = 'ask number 0'")
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 1, cached 0, left 0'
    assert count(db, 'select count(*) from embeddings') == 3


def test_limit_caps_texts_sent(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(3))
    configure(cli_env, fake.url)
    code, out, _ = embed_cmd(capsys, '--limit', '1')
    assert code == 0
    assert out.strip() == 'embedded 1, cached 0, left 2'


def test_oldest_episode_is_embedded_first(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(3))
    db.execute("update episodes set started_at = '2026-01-01T00:00Z' where ask_text = 'ask number 2'")
    configure(cli_env, fake.url)
    assert embed_cmd(capsys, '--limit', '1')[0] == 0
    row = db.execute('select ask_text from episodes where embed_sha256 is not null').fetchone()
    assert row == ('ask number 2',)


@pytest.mark.parametrize(
    ('mode', 'message'),
    [
        ('500', 'bdongle embed: HTTP 500'),
        ('nonjson', 'bdongle embed: bad response: '),
        ('wronglen', 'bdongle embed: bad response: '),
        ('short', 'bdongle embed: bad response: '),
        ('nodata', 'bdongle embed: bad response: '),
        ('noembedding', 'bdongle embed: bad response: '),
        ('noindex', 'bdongle embed: bad response: '),
        ('nan', 'bdongle embed: bad response: '),
        ('big', 'bdongle embed: bad response: '),
        ('bigint', 'bdongle embed: bad response: '),
        ('deep', 'bdongle embed: bad response: '),
    ],
)
def test_server_failures_exit_one_without_body(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], mode: str, message: str
) -> None:
    server = FakeEmbed(mode=mode).start()
    try:
        seed(db, distinct(2))
        configure(cli_env, server.url)
        code, _, err = embed_cmd(capsys)
    finally:
        server.stop()
    assert code == 1
    assert err.startswith(message)
    assert BODY_MARKER not in err
    assert len(err.strip().splitlines()) == 1
    assert count(db, 'select count(*) from embeddings') == 0


def test_refused_connection(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    server = FakeEmbed().start()
    url = server.url
    server.stop()
    seed(db, distinct(1))
    configure(cli_env, url)
    code, _, err = embed_cmd(capsys)
    assert code == 1
    assert err.startswith('bdongle embed: ')
    assert err.strip().split(': ', 1)[1] in {'URLError', 'ConnectionRefusedError'}


def test_failure_after_first_batch_keeps_it(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    server = FakeEmbed(fail_from=2).start()
    try:
        seed(db, distinct(3))
        configure(cli_env, server.url)
        code, out, err = embed_cmd(capsys, '--batch', '1')
    finally:
        server.stop()
    assert code == 1
    assert out.strip() == 'embedded 1, cached 0, left 2'
    assert err.startswith('bdongle embed: HTTP 500')
    assert count(db, 'select count(*) from embeddings') == 1
    assert count(db, 'select count(*) from episodes where embed_sha256 is not null') == 1


def test_hang_times_out_in_embedder() -> None:
    server = FakeEmbed(mode='hang').start()
    try:
        with pytest.raises(embed.EmbedError) as caught:
            embed.Embedder(server.url, MODEL, timeout=1).embed(['x'])
    finally:
        server.stop()
    assert str(caught.value) == 'TimeoutError'


def test_hang_times_out_in_command(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    quick = functools.partial(embed.Embedder, timeout=1)
    monkeypatch.setattr(embed, 'Embedder', quick)
    monkeypatch.setattr('brain_dongle.commands.embed.Embedder', quick, raising=False)
    server = FakeEmbed(mode='hang').start()
    try:
        seed(db, distinct(1))
        configure(cli_env, server.url)
        code, _, err = embed_cmd(capsys)
    finally:
        server.stop()
    assert code == 1
    assert err.strip() == 'bdongle embed: TimeoutError'


def test_not_configured(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = embed_cmd(capsys)
    assert code == 1
    assert out == ''
    assert err.strip() == 'bdongle embed: embed_url and embed_model are not configured'


def test_embedder_returns_vectors_in_input_order(fake: FakeEmbed) -> None:
    from tests.fakeembed import vector

    vectors = embed.Embedder(fake.url, MODEL).embed(['one', 'two', 'three'])
    assert vectors == [vector('one'), vector('two'), vector('three')]


def test_document_text_caps_and_strips() -> None:
    assert len(embed.document_text('a' * 30000, 'b')) == 24000
    assert embed.document_text('ask', None) == 'ask'
    assert embed.document_text('ask', 'final') == 'ask\n\nfinal'


def test_query_text() -> None:
    q = embed.query_text('x')
    assert q.endswith('\nQuery: x')
    assert q.startswith('Instruct: Given a search query, retrieve past work episodes that answer it\n')


def test_cross_run_cache_hit_marks_new_episode_without_request(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, [('same ask', 'same final')])
    configure(cli_env, fake.url)
    assert embed_cmd(capsys)[0] == 0
    sent = len(fake.requests)
    s = mk_session(db, 'sess-later')
    mk_turn(db, s, 0, 'user', 'same ask')
    mk_turn(db, s, 1, 'assistant', 'same final')
    episodes.build(db)
    assert count(db, 'select count(*) from episodes where embed_sha256 is null') == 1
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 0, cached 1, left 0'
    assert len(fake.requests) == sent
    assert count(db, 'select count(*) from episodes where embed_sha256 is not null') == 2


def test_model_switch_re_embeds(
    db: psycopg.Connection, cli_env: CliEnv, fake: FakeEmbed, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(db, distinct(2))
    configure(cli_env, fake.url, 'm1')
    assert embed_cmd(capsys)[1].strip() == 'embedded 2, cached 0, left 0'
    configure(cli_env, fake.url, 'm2')
    code, out, _ = embed_cmd(capsys)
    assert code == 0
    assert out.strip() == 'embedded 2, cached 0, left 0'
    assert count(db, "select count(*) from embeddings where model = 'm1'") == 2
    assert count(db, "select count(*) from embeddings where model = 'm2'") == 2
    assert fake.requests[-1]['model'] == 'm2'
