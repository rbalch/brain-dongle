import ast
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli, episodes
from tests.conftest import CliEnv
from tests.episode_fixtures import at, mk_call, mk_session, mk_turn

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
