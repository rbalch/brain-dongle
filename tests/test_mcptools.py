import asyncio
import re
from datetime import UTC, datetime
from typing import Any

import psycopg
import pytest

from brain_dongle import cli, embed, episodes, mcptools, server
from brain_dongle.config import Config
from tests.conftest import CliEnv, schema_url
from tests.episode_fixtures import mk_session, mk_turn
from tests.fakeembed import FakeEmbed
from tests.test_lessons import mk_lesson

MODEL = 'fake-embed'
REMOTE = 'git@github.com:acme/web.git'
CWD = '/home/u/code/acme/web'
HOME = '/home/ryan/code/x'  # the project the episode helper files episodes under


class BrokenEmbedder(embed.Embedder):
    def __init__(self) -> None:
        super().__init__('http://127.0.0.1:1/v1/', MODEL, timeout=1)

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise embed.EmbedError('embedder down')


def episode(
    db: psycopg.Connection,
    sid: str,
    ask: str,
    final: str = 'done',
    *,
    started: datetime | None = None,
    cwd: str = HOME,
) -> int:
    s = mk_session(db, sid, started=started, cwd=cwd) if started else mk_session(db, sid, cwd=cwd)
    mk_turn(db, s, 0, 'user', ask)
    mk_turn(db, s, 1, 'assistant', final)
    if started:
        db.execute('update turns set ts = %s where session_id = %s', (started, s))
    episodes.build(db)
    row = db.execute('select max(id) from episodes').fetchone()
    assert row is not None
    return row[0]


def remembered(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        'select text, scope_type, scope_value, tool, host, cwd, repo from remembered order by id'
    ).fetchall()


def serve_rows(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute('select tool, via, cwd, repo from serves order by id').fetchall()


# lessons_for


def test_lessons_for_returns_more_than_ten_and_logs_mcp(db: psycopg.Connection) -> None:
    for n in range(14):
        mk_lesson(db, f'rule number {n}', scope=('repo', 'web'))
    out = mcptools.lessons_for(db, cwd=CWD, remote=REMOTE)
    assert out.count('\n- #') == 14
    assert serve_rows(db) == [('mcp', 'mcp', CWD, 'web')]
    assert db.execute('select count(*) from serve_lessons').fetchone() == (14,)


def test_lessons_for_language(db: psycopg.Connection) -> None:
    mk_lesson(db, 'use ruff', scope=('language', 'python'))
    mk_lesson(db, 'use clippy', scope=('language', 'rust'))
    out = mcptools.lessons_for(db, cwd=CWD, language='python')
    assert 'use ruff' in out
    assert 'use clippy' not in out
    assert 'use ruff' not in mcptools.lessons_for(db, cwd=CWD)


def test_lessons_for_none_live(db: psycopg.Connection) -> None:
    assert mcptools.lessons_for(db, cwd=CWD, remote=REMOTE) == 'no live lessons for web'
    assert mcptools.lessons_for(db, cwd='/home/u/code/~') == 'no live lessons for /home/u/code/~'
    assert len(serve_rows(db)) == 2


@pytest.mark.parametrize(('limit', 'want'), [(0, 1), (-5, 1), (99, 50), (3, 3)])
def test_lessons_for_limit_clamps(db: psycopg.Connection, limit: int, want: int) -> None:
    for n in range(60):
        mk_lesson(db, f'g{n}', scope=('repo', 'web'))
    out = mcptools.lessons_for(db, cwd=CWD, remote=REMOTE, limit=limit)
    assert out.count('\n- #') == want


# search_episodes


def test_search_blocks_with_fake_embedder(db: psycopg.Connection) -> None:
    started = datetime(2026, 11, 5, 10, tzinfo=UTC)
    ep = episode(db, 's1', 'fix the quokka bug', 'patched quokka', started=started)
    episode(db, 's2', 'write docs')
    fake = FakeEmbed().start()
    try:
        out = mcptools.search_episodes(db, embed.Embedder(fake.url, MODEL), MODEL, cwd=HOME, query='quokka')
    finally:
        fake.stop()
    assert out.splitlines()[0].startswith(f'episode {ep} 2026-11-05 ')
    assert 'fix the quokka bug' in out
    assert 'patched quokka' in out
    assert 'write docs' not in out
    assert 'embedder unavailable' not in out


def test_search_without_embedder_is_text(db: psycopg.Connection) -> None:
    ep = episode(db, 's1', 'fix the quokka bug')
    out = mcptools.search_episodes(db, None, None, cwd=HOME, query='quokka')
    assert out.startswith(f'episode {ep} ')
    assert 'embedder unavailable' not in out


def test_search_embed_error_falls_back_and_says_so(db: psycopg.Connection) -> None:
    episode(db, 's1', 'fix the quokka bug')
    out = mcptools.search_episodes(db, BrokenEmbedder(), MODEL, cwd=HOME, query='quokka')
    assert out.splitlines()[0] == '(embedder unavailable; text search only)'
    assert 'fix the quokka bug' in out


def test_search_bad_since_is_an_error_string(db: psycopg.Connection) -> None:
    episode(db, 's1', 'fix the quokka bug')
    out = mcptools.search_episodes(db, None, None, cwd=HOME, query='quokka', since='yesterday')
    assert 'since' in out
    assert 'YYYY-MM-DD' in out
    assert 'episode ' not in out


def test_search_valid_since_filters(db: psycopg.Connection) -> None:
    episode(db, 's1', 'old quokka', started=datetime(2026, 1, 1, tzinfo=UTC))
    new = episode(db, 's2', 'new quokka', started=datetime(2026, 11, 1, tzinfo=UTC))
    out = mcptools.search_episodes(db, None, None, cwd=HOME, query='quokka', since='2026-06-01')
    assert out.startswith(f'episode {new} ')
    assert 'old quokka' not in out


def test_search_truncates_ask_and_final(db: psycopg.Connection) -> None:
    episode(db, 's1', 'quokka ' + 'a' * 500, 'z' * 500)
    out = mcptools.search_episodes(db, None, None, cwd=HOME, query='quokka')
    assert 'a' * 293 in out
    assert 'a' * 294 not in out
    assert 'z' * 300 in out
    assert 'z' * 301 not in out


@pytest.mark.parametrize(('limit', 'want'), [(0, 1), (99, 25), (4, 4)])
def test_search_clamps_limit(db: psycopg.Connection, limit: int, want: int) -> None:
    for n in range(30):
        episode(db, f's{n}', f'quokka number {n}')
    out = mcptools.search_episodes(db, None, None, cwd=HOME, query='quokka', limit=limit)
    assert out.count('episode ') == want


def test_search_no_hits(db: psycopg.Connection) -> None:
    assert mcptools.search_episodes(db, None, None, cwd=HOME, query='zzzz') == 'no episodes match'


# search stays home


def two_projects(db: psycopg.Connection) -> tuple[int, int]:
    web = episode(db, 'sw', 'quokka in web', cwd='/home/ryan/code/acme/web')
    app = episode(db, 'sa', 'quokka in app', cwd='/home/ryan/code/other/app')
    return web, app


def ids_in(out: str) -> list[int]:
    return [int(m) for m in re.findall(r'^(?:\[other codebase: [^\]]*\]\n)?episode (\d+) ', out, re.MULTILINE)]


def test_search_from_cwd_returns_only_home(db: psycopg.Connection) -> None:
    web, _ = two_projects(db)
    out = mcptools.search_episodes(db, None, None, cwd='/home/ryan/code/acme/web', query='quokka')
    assert ids_in(out) == [web]
    assert 'other codebase' not in out
    assert 'quokka in app' not in out


def at_home(db: psycopg.Connection, **kw: Any) -> list[int]:
    """Ids of a non-wide search for 'quokka' with the given cwd/remote."""
    return ids_in(mcptools.search_episodes(db, None, None, query='quokka', **kw))


B_WEB = '/home/ryan/code/clientB/web'


@pytest.mark.parametrize('remote', [None, 'git@github.com:clientB/web.git'])
def test_other_clients_same_repo_name_are_not_home(db: psycopg.Connection, remote: str | None) -> None:
    mine = episode(db, 'b1', 'quokka b', cwd=B_WEB)
    episode(db, 'a1', 'quokka a', cwd='/home/ryan/code/clientA/web')
    episode(db, 'a2', 'quokka A', cwd='/home/ryan/code/clientA/Web')
    assert at_home(db, cwd=B_WEB, remote=remote) == [mine]


def test_a_folder_in_the_middle_is_not_home(db: psycopg.Connection) -> None:
    mine = episode(db, 'b1', 'quokka b', cwd='/home/ryan/code/clientB/app')
    episode(db, 'x1', 'quokka x', cwd='/home/ryan/code/app/x')
    episode(db, 'x2', 'quokka secret', cwd='/home/ryan/code/app/clientAsecret')
    assert at_home(db, cwd='/home/ryan/code/clientB/app') == [mine]


def test_whole_folders_only(db: psycopg.Connection) -> None:
    mine = episode(db, 'w1', 'quokka web', cwd='/home/ryan/code/acme/web')
    episode(db, 'w2', 'quokka webby', cwd='/home/ryan/code/acme/webby')
    assert at_home(db, cwd='/home/ryan/code/acme/web') == [mine]


def test_worktrees_are_home_both_ways(db: psycopg.Connection) -> None:
    web = episode(db, 'r1', 'quokka root', cwd='/home/ryan/code/acme/web')
    tree = episode(db, 'r2', 'quokka tree', cwd='/home/ryan/code/acme/web/.claude/worktrees/a')
    wt = '/home/ryan/code/acme/web/.claude/worktrees/a'
    assert sorted(at_home(db, cwd='/home/ryan/code/acme/web')) == sorted([web, tree])
    assert sorted(at_home(db, cwd=wt)) == sorted([web, tree])


def test_worktree_with_a_remote(db: psycopg.Connection) -> None:
    web = episode(db, 'r1', 'quokka root', cwd='/home/ryan/code/acme/web')
    tree = episode(db, 'r2', 'quokka tree', cwd='/home/ryan/code/acme/web/.claude/worktrees/a')
    wt = '/home/ryan/code/acme/web/.claude/worktrees/a'
    assert sorted(at_home(db, cwd=wt, remote='git@github.com:other/web.git')) == sorted([web, tree])


def test_case_folded_root(db: psycopg.Connection) -> None:
    web = episode(db, 'c1', 'quokka c', cwd='/home/ryan/code/acme/Web')
    assert at_home(db, cwd='/home/ryan/code/acme/web') == [web]


def test_owner_widening_needs_the_local_parent_to_match(db: psycopg.Connection) -> None:
    web = episode(db, 'o1', 'quokka web', cwd='/home/ryan/code/acme/web')
    api = episode(db, 'o2', 'quokka api', cwd='/home/ryan/code/acme/api')
    remote = 'git@github.com:acme/web.git'
    assert sorted(at_home(db, cwd='/home/ryan/code/acme/web', remote=remote)) == sorted([web, api])
    assert at_home(db, cwd='/home/ryan/code/acme/web') == [web]
    # a local parent that differs from the owner widens nothing
    other = episode(db, 'o3', 'quokka other', cwd='/home/ryan/code/clientB/web')
    episode(db, 'o4', 'quokka sibling', cwd='/home/ryan/code/clientB/api')
    assert at_home(db, cwd='/home/ryan/code/clientB/web', remote=remote) == [other]


def test_wide_marks_other_clients_same_repo_name(db: psycopg.Connection) -> None:
    mine = episode(db, 'b1', 'quokka b', cwd=B_WEB)
    episode(db, 'a1', 'quokka a', cwd='/home/ryan/code/clientA/web')
    out = mcptools.search_episodes(db, None, None, query='quokka', cwd=B_WEB, wide=True)
    assert mine in ids_in(out)
    assert out.count('[other codebase: ~/code/clientA/web]\nepisode ') == 1
    assert out.count('[other codebase:') == 1


def test_search_cwd_folders_never_widen(db: psycopg.Connection) -> None:
    episode(db, 'sx', 'quokka in xy', cwd='/home/ryan/code/x/y')
    out = mcptools.search_episodes(db, None, None, cwd='/home/ryan/code/acme/web', query='quokka')
    assert out == 'no episodes match'


def test_search_home_limit_means_home_results(db: psycopg.Connection) -> None:
    for n in range(6):
        episode(db, f'o{n}', f'quokka other {n}', cwd='/home/ryan/code/other/app')
    web = [episode(db, f'w{n}', f'quokka web {n}', cwd='/home/ryan/code/acme/web') for n in range(3)]
    out = mcptools.search_episodes(db, None, None, cwd='/home/ryan/code/acme/web', query='quokka', limit=3)
    assert sorted(ids_in(out)) == sorted(web)


def test_search_not_wide_needs_cwd(db: psycopg.Connection) -> None:
    two_projects(db)
    out = mcptools.search_episodes(db, None, None, query='quokka')
    assert 'cwd' in out
    assert 'wide' in out
    assert 'episode ' not in out


def test_search_wide_marks_other_codebases(db: psycopg.Connection) -> None:
    web, app = two_projects(db)
    out = mcptools.search_episodes(db, None, None, cwd='/home/ryan/code/acme/web', wide=True, query='quokka')
    assert sorted(ids_in(out)) == sorted([web, app])
    assert out.count('[other codebase: ~/code/other/app]\nepisode ') == 1
    assert '[other codebase: ~/code/acme/web]' not in out
    assert out.count('[other codebase:') == 1


def test_search_wide_without_cwd_marks_all(db: psycopg.Connection) -> None:
    two_projects(db)
    out = mcptools.search_episodes(db, None, None, wide=True, query='quokka')
    assert out.count('[other codebase:') == 2


def test_search_home_with_fake_embedder(db: psycopg.Connection) -> None:
    web, _ = two_projects(db)
    fake = FakeEmbed().start()
    try:
        out = mcptools.search_episodes(
            db, embed.Embedder(fake.url, MODEL), MODEL, cwd='/home/ryan/code/acme/web', query='quokka'
        )
    finally:
        fake.stop()
    assert ids_in(out) == [web]


def test_search_tool_description_names_the_caution(db: psycopg.Connection, test_schema: str) -> None:
    mcp = server.build_mcp(Config(database_url=schema_url(test_schema)))
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert set(tools['search'].input_schema['properties']) == {
        'query',
        'cwd',
        'git_remote',
        'wide',
        'project',
        'since',
        'corrected',
        'limit',
    }
    desc = tools['search'].description or ''
    for phrase in ('for this codebase', 'wide=true', 'different client', 'never copy their code'):
        assert phrase in desc
    remember_desc = tools['remember'].description or ''
    assert 'git remote URL as git_remote' in remember_desc


def test_search_wrapper_is_home_by_default(db: psycopg.Connection, test_schema: str) -> None:
    web, _ = two_projects(db)
    mcp = server.build_mcp(Config(database_url=schema_url(test_schema)))
    out = call(mcp, 'search', {'query': 'quokka', 'cwd': '/home/ryan/code/acme/web'})
    assert ids_in(out) == [web]
    assert 'cwd' in call(mcp, 'search', {'query': 'quokka'})
    assert out != call(mcp, 'search', {'query': 'quokka', 'cwd': '/home/ryan/code/acme/web', 'wide': True})


@pytest.mark.parametrize('cwd', ['', '   '])
def test_blank_cwd_is_none(db: psycopg.Connection, cwd: str) -> None:
    out = mcptools.lessons_for(db, cwd=cwd)
    assert out == 'no live lessons for this place'
    mcptools.remember(db, text='a rule', cwd=cwd)
    assert remembered(db)[0][5:] == (None, None)


# remember


def test_remember_plain_text_has_null_scope(db: psycopg.Connection) -> None:
    out = mcptools.remember(db, text='  migrations are numbered up front  ', cwd=CWD, remote=REMOTE, tool='mcp')
    assert re.fullmatch(r'saved \(#\d+\); braindongle files it tonight as a candidate lesson', out)
    assert remembered(db) == [('migrations are numbered up front', None, None, 'mcp', None, CWD, 'web')]


def test_remember_without_cwd_has_null_cwd_and_repo(db: psycopg.Connection) -> None:
    mcptools.remember(db, text='x rule', remote=REMOTE)
    assert remembered(db)[0][5:] == (None, None)


@pytest.mark.parametrize(
    ('scope', 'want'),
    [
        ('global', ('global', None)),
        ('repo', ('repo', 'web')),
        ('org', ('org', 'acme')),
        ('org:acme', ('org', 'acme')),
        ('repo:other', ('repo', 'other')),
        ('language:python', ('language', 'python')),
    ],
)
def test_remember_scopes(db: psycopg.Connection, scope: str, want: tuple[str, str | None]) -> None:
    out = mcptools.remember(db, text='a rule', cwd=CWD, remote=REMOTE, scope=scope)
    assert out.startswith('saved (#')
    assert remembered(db)[0][1:3] == want


@pytest.mark.parametrize(
    'kw',
    [
        {'text': ''},
        {'text': '   \n'},
        {'text': 'x' * 1001},
        {'text': 'a\x00b'},
        {'text': 'ok', 'scope': 'bogus'},
        {'text': 'ok', 'scope': 'team:x'},
        {'text': 'ok', 'scope': 'repo:'},
        {'text': 'ok', 'scope': 'repo'},
        {'text': 'ok', 'scope': 'org'},
    ],
)
def test_remember_errors_write_nothing(db: psycopg.Connection, kw: dict[str, Any]) -> None:
    out = mcptools.remember(db, **kw)
    assert out
    assert not out.startswith('saved')
    assert remembered(db) == []


def test_remember_1000_chars_is_ok(db: psycopg.Connection) -> None:
    assert mcptools.remember(db, text='x' * 1000).startswith('saved (#')


# migration


def test_scope_type_check(db: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("insert into remembered (text, scope_type) values ('t', 'bogus')")


def test_deleting_a_lesson_nulls_the_link(db: psycopg.Connection) -> None:
    lid = mk_lesson(db, 'a rule')
    db.execute('insert into remembered (text, filed_at, lesson_id) values (%s, now(), %s)', ('t', lid))
    db.execute('delete from lessons where id = %s', (lid,))
    assert db.execute('select lesson_id, filed_at is not null from remembered').fetchone() == (None, True)


# build_mcp


def test_build_mcp_lists_exactly_three_tools(db: psycopg.Connection, test_schema: str) -> None:
    mcp = server.build_mcp(Config(database_url=schema_url(test_schema)))
    tools = {t.name: t for t in asyncio.run(mcp.list_tools())}
    assert set(tools) == {'lessons', 'search', 'remember'}

    def params(name: str) -> tuple[set[str], set[str]]:
        schema = tools[name].input_schema
        return set(schema['properties']), set(schema.get('required', []))

    assert params('lessons') == ({'cwd', 'git_remote', 'language', 'limit'}, {'cwd'})
    assert params('search') == (
        {'query', 'cwd', 'git_remote', 'wide', 'project', 'since', 'corrected', 'limit'},
        {'query'},
    )
    assert params('remember') == ({'text', 'cwd', 'git_remote', 'scope'}, {'text'})
    assert 'cwd' in (tools['lessons'].description or '')
    assert 'cwd' in (tools['remember'].description or '')


def call(mcp: Any, name: str, args: dict[str, Any]) -> str:
    result = asyncio.run(mcp.call_tool(name, args))
    return ''.join(c.text for c in result.content)


def test_wrappers_use_tool_mcp_and_their_own_connection(db: psycopg.Connection, test_schema: str) -> None:
    mcp = server.build_mcp(Config(database_url=schema_url(test_schema)))
    mk_lesson(db, 'Keep replies short.')
    assert 'Keep replies short.' in call(mcp, 'lessons', {'cwd': CWD, 'git_remote': REMOTE})
    assert call(mcp, 'remember', {'text': 'be brief', 'cwd': CWD, 'git_remote': REMOTE}).startswith('saved (#')
    assert 'no episodes match' in call(mcp, 'search', {'query': 'zzzz', 'cwd': CWD})
    assert serve_rows(db) == [('mcp', 'mcp', CWD, 'web')]
    assert remembered(db) == [('be brief', None, None, 'mcp', None, CWD, 'web')]


# bdongle remembered


def run_remembered(capsys: pytest.CaptureFixture[str], *argv: str) -> list[str]:
    capsys.readouterr()
    assert cli.main(['remembered', *argv]) == 0
    return capsys.readouterr().out.splitlines()


def stamp(t: datetime, minute: int) -> str:
    return t.replace(minute=minute).astimezone().strftime('%Y-%m-%d %H:%M')


def test_remembered_cli_rows(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    lid = mk_lesson(db, 'r')
    gone = mk_lesson(db, 'g')
    ins = (
        'insert into remembered (at, text, scope_type, scope_value, tool, repo, filed_at, lesson_id, error)'
        ' values (%s, %s, %s, %s, %s, %s, %s, %s, %s)'
    )
    t = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
    db.execute(ins, (t.replace(minute=1), 'waiting one', None, None, 'mcp', 'web', None, None, None))
    db.execute(ins, (t.replace(minute=2), 'filed one', 'global', None, 'mcp', None, t, lid, None))
    db.execute(ins, (t.replace(minute=3), 'gone one', 'repo', 'web', None, 'web', t, gone, None))
    db.execute('delete from lessons where id = %s', (gone,))
    db.execute(ins, (t.replace(minute=4), 'bad one', None, None, 'mcp', 'web', None, None, 'boom'))
    long = 'line one\nline two ' + 'x' * 100
    db.execute(ins, (t.replace(minute=5), long, 'org', 'acme', 'mcp', 'web', None, None, None))
    out = run_remembered(capsys)
    assert len(out) == 5
    assert out[0].startswith(f'#5 {stamp(t, 5)} mcp web [org:acme] line one⏎line two ')
    assert out[0].endswith(' → waiting')
    body = out[0].split('] ', 1)[1].rsplit(' → ', 1)[0]
    assert len(body) == 80
    assert out[1] == f'#4 {stamp(t, 4)} mcp web [model picks] bad one → error: boom'
    assert out[2] == f'#3 {stamp(t, 3)} - web [repo:web] gone one → filed (lesson gone)'
    assert out[3] == f'#2 {stamp(t, 2)} mcp - [global] filed one → lesson #{lid}'
    assert out[4] == f'#1 {stamp(t, 1)} mcp web [model picks] waiting one → waiting'
    assert run_remembered(capsys, '--limit', '2') == out[:2]


# fix round 3: not-a-repo roots, and the mutations that survived

NOT_REPOS = ['/home/ryan/code', '/home/ryan/code/', '/home/ryan', '/']


def secrets_and_roots(db: psycopg.Connection) -> list[int]:
    return [
        episode(db, 'n1', 'quokka secret', cwd='/home/ryan/code/clientx/secret'),
        episode(db, 'n2', 'quokka code', cwd='/home/ryan/code'),
        episode(db, 'n3', 'quokka tilde', cwd='/home/ryan'),
    ]


@pytest.mark.parametrize('cwd', NOT_REPOS)
def test_not_a_repo_root_is_an_error_not_home(db: psycopg.Connection, cwd: str) -> None:
    secrets_and_roots(db)
    out = mcptools.search_episodes(db, None, None, query='quokka', cwd=cwd)
    assert 'wide=true' in out
    assert 'episode ' not in out


@pytest.mark.parametrize('cwd', NOT_REPOS)
def test_not_a_repo_root_wide_marks_every_block(db: psycopg.Connection, cwd: str) -> None:
    secrets_and_roots(db)
    out = mcptools.search_episodes(db, None, None, query='quokka', cwd=cwd, wide=True)
    assert out.count('episode ') == 3
    assert out.count('[other codebase:') == 3


def test_two_folders_below_home_is_a_repo(db: psycopg.Connection) -> None:
    mine = episode(db, 'm1', 'quokka mine', cwd='/home/ryan/code/acme')
    episode(db, 'm2', 'quokka other', cwd='/home/ryan/code/other')
    assert at_home(db, cwd='/home/ryan/code/acme') == [mine]


def test_owner_named_like_the_parent_never_widens_to_a_non_repo(db: psycopg.Connection) -> None:
    web = episode(db, 'p1', 'quokka web', cwd='/home/ryan/code/web')
    episode(db, 'p2', 'quokka secret', cwd='/home/ryan/code/clientx/secret')
    assert at_home(db, cwd='/home/ryan/code/web', remote='git@github.com:code/web.git') == [web]


def test_owner_widening_needs_a_remote(db: psycopg.Connection) -> None:
    web = episode(db, 'o1', 'quokka web', cwd='/home/ryan/code/acme/web')
    episode(db, 'o2', 'quokka api', cwd='/home/ryan/code/acme/api')
    assert at_home(db, cwd='/home/ryan/code/acme/web') == [web]


def test_the_root_is_cut_at_the_last_matching_folder(db: psycopg.Connection) -> None:
    mine = episode(db, 'l1', 'quokka mine', cwd='/home/ryan/code/web/apps/web')
    episode(db, 'l2', 'quokka other', cwd='/home/ryan/code/web/other')
    assert at_home(db, cwd='/home/ryan/code/web/apps/web') == [mine]


def test_the_cut_ignores_case(db: psycopg.Connection) -> None:
    mine = episode(db, 'k1', 'quokka mine', cwd='/home/ryan/code/Acme/Web/sub')
    other = episode(db, 'k2', 'quokka same repo', cwd='/home/ryan/code/Acme/Web/other')
    episode(db, 'k3', 'quokka not', cwd='/home/ryan/code/Acme/Webby')
    got = at_home(db, cwd='/home/ryan/code/Acme/Web/sub/deeper', remote='git@github.com:x/web.git')
    assert sorted(got) == sorted([mine, other])


def test_trailing_slashes_are_ignored(db: psycopg.Connection) -> None:
    sub = episode(db, 't1', 'quokka sub', cwd='/home/ryan/code/acme/web/sub')
    slash = episode(db, 't2', 'quokka slash', cwd='/home/ryan/code/acme/web/')
    # no folder equals the repo name, so the root is the whole cwd, trailing slash and all
    assert at_home(db, cwd='/home/ryan/code/acme/web/sub/', remote='git@github.com:x/zzz.git') == [sub]
    assert sorted(at_home(db, cwd='/home/ryan/code/acme/web')) == sorted([sub, slash])


def test_project_filter_applies_at_home(db: psycopg.Connection) -> None:
    episode(db, 'f1', 'quokka web', cwd='/home/ryan/code/acme/web')
    tree = episode(db, 'f2', 'quokka tree', cwd='/home/ryan/code/acme/web/.claude/worktrees/a')
    assert at_home(db, cwd='/home/ryan/code/acme/web', project='worktrees') == [tree]


def test_blank_cwd_search_is_the_cwd_error(db: psycopg.Connection) -> None:
    two_projects(db)
    for cwd in ('', '   '):
        out = mcptools.search_episodes(db, None, None, query='quokka', cwd=cwd)
        assert out.startswith('search needs cwd')
        assert 'episode ' not in out


def test_search_wrapper_passes_git_remote(db: psycopg.Connection, test_schema: str) -> None:
    web = episode(db, 'g1', 'quokka web', cwd='/home/ryan/code/acme/web')
    api = episode(db, 'g2', 'quokka api', cwd='/home/ryan/code/acme/api')
    mcp = server.build_mcp(Config(database_url=schema_url(test_schema)))
    args = {'query': 'quokka', 'cwd': '/home/ryan/code/acme/web'}
    assert ids_in(call(mcp, 'search', args)) == [web]
    out = call(mcp, 'search', {**args, 'git_remote': 'git@github.com:acme/web.git'})
    assert sorted(ids_in(out)) == sorted([web, api])


def test_equal_ranks_list_newest_first(db: psycopg.Connection) -> None:
    new = episode(db, 'd1', 'quokka same', cwd=HOME, started=datetime(2026, 6, 1, tzinfo=UTC))
    old = episode(db, 'd2', 'quokka same', cwd=HOME, started=datetime(2026, 1, 1, tzinfo=UTC))
    assert at_home(db, cwd=HOME) == [new, old]


def test_worktree_named_after_an_ancestor_folder(db: psycopg.Connection) -> None:
    web = episode(db, 'a1', 'quokka web', cwd='/home/ryan/code/acme/web')
    episode(db, 'a2', 'quokka api', cwd='/home/ryan/code/acme/api')
    wt = '/home/ryan/code/acme/web/.claude/worktrees/acme'
    assert at_home(db, cwd=wt) == [web]
