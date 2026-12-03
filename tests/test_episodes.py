from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import LiteralString

import psycopg
import pytest

from brain_dongle import cli, episodes
from brain_dongle.commands import episodes as episodes_cmd
from tests.conftest import CliEnv
from tests.episode_fixtures import (
    BASE,
    COMMAND,
    NOTIFICATION,
    REMINDER,
    abc_session,
    at,
    bump,
    corrections_case,
    mk_call,
    mk_session,
    mk_turn,
    turn_id,
)


def eps(db: psycopg.Connection) -> list[tuple]:
    """(id, seq, first_seq, last_seq, turns, tool_calls, corrections, ask, final, prev) by session then seq."""
    return db.execute(
        'select id, seq, first_seq, last_seq, turns, tool_calls, corrections, ask_text, final_text, prev_episode_id'
        ' from episodes order by session_id, seq'
    ).fetchall()


def cmd(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(['episodes', *argv])
    return code, capsys.readouterr().out


# is_ask


@pytest.mark.parametrize(
    'prefix',
    [
        '<task-notification>',
        '<local-command-stdout>',
        '<local-command-caveat>',
        '<bash-input>',
        '<bash-stdout>',
        '<bash-stderr>',
        'Caveat: the messages below',
        'This session is being continued from',
        '[Request interrupted by user]',
        '# AGENTS.md instructions for /x',
        '<environment_context>',
        '<user_instructions>',
        '<user_shell_command>',
        '<recommended_plugins>',
        'Base directory for this skill: /x',
    ],
)
def test_is_ask_prefixes_are_not_asks(prefix: str) -> None:
    assert episodes.is_ask(prefix + ' more') is None
    assert episodes.is_ask(REMINDER + '\n' + prefix + ' more') is None


def test_is_ask_reminder_only_and_empty() -> None:
    assert episodes.is_ask(REMINDER) is None
    assert episodes.is_ask(REMINDER + '\n' + REMINDER + '  \n') is None
    assert episodes.is_ask('   \n') is None
    assert episodes.is_ask('') is None


def test_is_ask_strips_reminders_and_whitespace() -> None:
    assert episodes.is_ask(REMINDER + '\n\nfix the build') == 'fix the build'
    assert episodes.is_ask(REMINDER + '\n' + REMINDER + '\nfix the build') == 'fix the build'
    assert episodes.is_ask('  hello there \n') == 'hello there'


def test_is_ask_slash_commands() -> None:
    assert episodes.is_ask(COMMAND + '<command-args>m2 plan</command-args>') == '/planner m2 plan'
    assert episodes.is_ask(COMMAND + '<command-args></command-args>') == '/planner'
    assert episodes.is_ask(COMMAND) == '/planner'
    bare = '<command-message>x</command-message>\n<command-name>planner</command-name>'
    assert episodes.is_ask(bare) == '/planner'


# build: boundaries


def test_build_boundaries_counts_and_links(db: psycopg.Connection) -> None:
    s = abc_session(db)
    mk_call(db, turn_id(db, s, 1), minute=1)
    mk_call(db, turn_id(db, s, 1), minute=1)
    mk_call(db, turn_id(db, s, 5), minute=9)
    result = episodes.build(db)
    assert (result.sessions, result.episodes, result.skipped_turns) == (1, 2, 1)
    a, b = eps(db)
    assert a[1:] == (1, 0, 3, 4, 2, 0, 'ask A', 'reply two', None)
    assert b[1:] == (2, 4, 5, 2, 1, 0, 'ask B', 'reply three', a[0])
    times = db.execute('select started_at, ended_at from episodes order by seq').fetchall()
    assert times == [(at(0), at(3)), (at(4), at(9))]  # ended_at takes the latest call ts as well as turn ts


def test_final_text_skips_empty_assistant_turns_and_is_null_when_none(db: psycopg.Connection) -> None:
    s = mk_session(db, 'f1')
    mk_turn(db, s, 0, 'user', 'ask A')
    mk_turn(db, s, 1, 'assistant', 'the answer')
    mk_turn(db, s, 2, 'assistant', '')
    mk_turn(db, s, 3, 'assistant', None)
    mk_turn(db, s, 4, 'user', 'ask B')
    episodes.build(db)
    a, b = eps(db)
    assert a[8] == 'the answer'
    assert b[8] is None


def test_turns_before_first_ask_belong_to_no_episode(db: psycopg.Connection) -> None:
    s = mk_session(db, 'pre')
    mk_turn(db, s, 0, 'assistant', 'preamble')
    mk_turn(db, s, 1, 'user', NOTIFICATION)
    mk_turn(db, s, 2, 'user', 'first ask')
    mk_turn(db, s, 3, 'assistant', 'ok')
    result = episodes.build(db)
    assert (result.episodes, result.skipped_turns) == (1, 1)
    (only,) = eps(db)
    assert only[2:5] == (2, 3, 2)


def test_session_without_asks_yields_none_but_is_recorded(db: psycopg.Connection) -> None:
    s = mk_session(db, 'noask')
    mk_turn(db, s, 0, 'user', NOTIFICATION)
    mk_turn(db, s, 1, 'assistant', 'hm')
    result = episodes.build(db)
    assert (result.sessions, result.episodes) == (1, 0)
    assert eps(db) == []
    assert db.execute('select session_id from episode_builds').fetchall() == [(s,)]
    assert episodes.build(db).sessions == 0


def test_project_home_replaced_with_tilde(db: psycopg.Connection) -> None:
    for sid, cwd in (('p1', '/home/ryan/code/x'), ('p2', '/Users/ryan/code/x'), ('p3', None), ('p4', '/srv/home/x')):
        s = mk_session(db, sid, cwd=cwd)
        mk_turn(db, s, 0, 'user', f'ask {sid}')
    episodes.build(db)
    got = dict(db.execute('select ask_text, project from episodes').fetchall())
    assert got == {'ask p1': '~/code/x', 'ask p2': '~/code/x', 'ask p3': None, 'ask p4': '/srv/home/x'}


# subagents


def attached(db: psycopg.Connection) -> dict[str, str]:
    return dict(
        db.execute(
            'select s.source_session_id, e.ask_text from episode_subagents x'
            ' join sessions s on s.id = x.session_id join episodes e on e.id = x.episode_id'
        ).fetchall()
    )


def count(db: psycopg.Connection, sql: LiteralString, params: tuple = ()) -> int:
    row = db.execute(sql, params).fetchone()
    assert row is not None
    return row[0]


def test_subagent_attaches_to_window_and_counts(db: psycopg.Connection) -> None:
    parent = abc_session(db)  # A at minute 0, B at minute 4
    sub = mk_session(db, 'sess-abc/agent-1', parent=parent, started=at(4) + timedelta(seconds=30))
    st = mk_turn(db, sub, 0, 'user', 'sub ask')
    mk_turn(db, sub, 1, 'assistant', 'sub reply')
    mk_call(db, st)
    orphan = mk_session(db, 'gone/agent-9', parent=None, meta={'parent_source_session_id': 'gone'})
    mk_turn(db, orphan, 0, 'user', 'orphan ask')
    result = episodes.build(db)
    assert result.episodes == 2
    assert attached(db) == {'sess-abc/agent-1': 'ask B'}
    a, b = eps(db)
    assert (a[4], a[5]) == (4, 0)
    assert (b[4], b[5]) == (2 + 2, 1)  # B's two turns plus the subagent's two; its one call
    assert count(db, 'select count(*) from episodes where session_id in (%s, %s)', (sub, orphan)) == 0
    assert count(db, 'select count(*) from episode_builds where session_id in (%s, %s)', (sub, orphan)) == 0


def test_subagent_before_first_ask_or_without_start_attaches_to_first(db: psycopg.Connection) -> None:
    parent = abc_session(db)
    early = mk_session(db, 'sess-abc/agent-early', parent=parent, started=BASE - timedelta(hours=1))
    mk_turn(db, early, 0, 'assistant', 'x')
    undated = mk_session(db, 'sess-abc/agent-undated', parent=parent, started=None)
    mk_turn(db, undated, 0, 'assistant', 'y')
    episodes.build(db)
    assert attached(db) == {'sess-abc/agent-early': 'ask A', 'sess-abc/agent-undated': 'ask A'}


def test_subagent_of_parent_without_episodes_is_not_attached(db: psycopg.Connection) -> None:
    parent = mk_session(db, 'noasks')
    mk_turn(db, parent, 0, 'user', NOTIFICATION)
    mk_turn(db, parent, 1, 'assistant', 'x')
    sub = mk_session(db, 'noasks/agent-1', parent=parent)
    mk_turn(db, sub, 0, 'user', 'sub')
    assert episodes.build(db).episodes == 0
    assert count(db, 'select count(*) from episode_subagents') == 0


def test_rebuild_replaces_subagent_links(db: psycopg.Connection) -> None:
    parent = abc_session(db)
    sub = mk_session(db, 'sess-abc/agent-1', parent=parent, started=at(4))
    mk_turn(db, sub, 0, 'assistant', 'x')
    episodes.build(db)
    assert attached(db) == {'sess-abc/agent-1': 'ask B'}
    db.execute('update sessions set started_at = %s where id = %s', (at(1), sub))
    bump(db, parent)
    assert episodes.build(db).sessions == 1
    assert attached(db) == {'sess-abc/agent-1': 'ask A'}
    assert count(db, 'select count(*) from episode_subagents') == 1


def test_subagent_version_change_rebuilds_parent(db: psycopg.Connection) -> None:
    parent = abc_session(db)
    sub = mk_session(db, 'sess-abc/agent-1', parent=parent, started=at(1))
    mk_turn(db, sub, 0, 'assistant', 'x')
    episodes.build(db)
    bump(db, sub)
    assert episodes.build(db).sessions == 1


# rebuild semantics


def test_built_at_survives_rebuild(db: psycopg.Connection) -> None:
    abc_session(db)
    episodes.build(db)
    before = db.execute('select id, built_at from episodes order by id').fetchall()
    assert len(before) == 2
    assert episodes.build(db, rebuild=True).sessions == 1
    assert db.execute('select id, built_at from episodes order by id').fetchall() == before


def test_idempotent_and_only_changed_sessions_rebuild(db: psycopg.Connection) -> None:
    one = abc_session(db, 'one')
    abc_session(db, 'two')
    first = episodes.build(db)
    assert (first.sessions, first.episodes) == (2, 4)
    snapshot = eps(db)
    again = episodes.build(db)
    assert (again.sessions, again.episodes, again.skipped_turns) == (0, 0, 0)
    assert eps(db) == snapshot
    bump(db, one)
    assert episodes.build(db).sessions == 1
    assert eps(db) == snapshot
    assert episodes.build(db, rebuild=True).sessions == 2
    assert eps(db) == snapshot


def test_ask_turning_into_a_notification_deletes_its_episode(db: psycopg.Connection) -> None:
    s = abc_session(db)
    episodes.build(db)
    a, b = eps(db)
    db.execute('update turns set text = %s where session_id = %s and seq = 4', (NOTIFICATION, s))
    bump(db, s)
    episodes.build(db)
    (only,) = eps(db)
    assert only[0] == a[0]
    assert only[3:5] == (5, 6)  # A now runs to the end of the session
    assert count(db, 'select count(*) from episodes where id = %s', (b[0],)) == 0


def test_new_ask_keeps_existing_ids_and_relinks(db: psycopg.Connection) -> None:
    s = abc_session(db)
    episodes.build(db)
    a, b = eps(db)
    db.execute("update turns set text = 'ask C' where session_id = %s and seq = 2", (s,))
    bump(db, s)
    episodes.build(db)
    got = eps(db)
    assert [e[0] for e in got if e[7] in ('ask A', 'ask B')] == [a[0], b[0]]
    c = next(e for e in got if e[7] == 'ask C')
    assert [e[1] for e in got] == [1, 2, 3]
    assert next(e for e in got if e[7] == 'ask B')[9] == c[0]


# corrections


def test_corrections_counted_from_range_and_subagents(db: psycopg.Connection) -> None:
    corrections_case(db)
    episodes.build(db)
    a, b = eps(db)
    assert (a[6], b[6]) == (1, 1)


def test_list_corrected(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    corrections_case(db)
    episodes.build(db)
    code, out = cmd(capsys, 'list', '--corrected')
    assert code == 0
    assert len(out.strip().splitlines()) == 2
    assert all(' corrected ' in line for line in out.splitlines())


# CLI


def test_group_alone_prints_help(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = cmd(capsys)
    assert code == 2
    assert 'build' in out and 'list' in out and 'show' in out


def test_build_command_output(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    abc_session(db)
    assert cmd(capsys, 'build') == (0, 'built 2 episodes from 1 sessions (1 user turns not asks)\n')
    assert cmd(capsys, 'build') == (0, 'built 0 episodes from 0 sessions (0 user turns not asks)\n')
    assert cmd(capsys, 'build', '--rebuild') == (0, 'built 2 episodes from 1 sessions (1 user turns not asks)\n')


def test_list_line_format_and_order(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = abc_session(db)
    mk_call(db, turn_id(db, s, 1))
    episodes.build(db)
    code, out = cmd(capsys, 'list')
    assert code == 0
    ids = {e[7]: e[0] for e in eps(db)}
    assert out.splitlines() == [
        f'{ids["ask B"]} 2026-12-01 10:04 claude hostA ~/code/x 2t 0c ask B',
        f'{ids["ask A"]} 2026-12-01 10:00 claude hostA ~/code/x 4t 1c ask A',
    ]


def test_list_null_project_corrected_flag_and_truncation(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = mk_session(db, 'np', cwd=None)
    t = mk_turn(db, s, 0, 'user', 'x' * 200 + '\nsecond line')
    mk_call(db, t, outcome='denied')
    episodes.build(db)
    (line,) = cmd(capsys, 'list')[1].splitlines()
    head, _, ask = line.partition(' 1t 1c corrected ')
    assert head.endswith('claude hostA -')
    assert ask == 'x' * 120


def test_list_cleans_escapes_and_newlines(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = mk_session(db, 'esc')
    mk_turn(db, s, 0, 'user', 'a\x1b[31mred\x1b[0m\nb\x07c')
    episodes.build(db)
    out = cmd(capsys, 'list')[1]
    assert '\x1b' not in out and '\x07' not in out
    assert len(out.splitlines()) == 1
    assert out.strip().endswith('ared⏎bc')


def test_list_filters(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    s1 = mk_session(db, 'alpha-1', cwd='/home/ryan/code/Widget', started=datetime(2026, 11, 30, 23, 0, tzinfo=UTC))
    mk_turn(db, s1, 0, 'user', 'old widget work')
    db.execute("update turns set ts = '2026-11-30T23:30:00Z'")
    s2 = mk_session(db, 'beta-2', cwd='/home/ryan/code/other')
    mk_turn(db, s2, 0, 'user', 'new other work')
    mk_turn(db, s2, 1, 'assistant', 'hm', interrupted=True)
    episodes.build(db)

    def texts(*argv: str) -> list[str]:
        out = cmd(capsys, 'list', *argv)[1].splitlines()
        return [line.split('c ', 1)[1].removeprefix('corrected ') for line in out]

    assert texts('--session', 'alpha') == ['old widget work']
    assert texts('--session', 'zzz') == []
    assert texts('--project', 'WIDGET') == ['old widget work']
    assert texts('--since', '2026-12-01') == ['new other work']
    assert texts('--since', '2026-11-30') == ['new other work', 'old widget work']
    assert texts('--corrected') == ['new other work']
    assert texts('--limit', '1') == ['new other work']
    assert cmd(capsys, 'list', '--limit', '0') == (0, '')


def test_filter_sql_shapes() -> None:
    sql, params = episodes.filter_sql(episodes.Filters(project=None, since=None, corrected=False))
    assert params == []
    assert 'corrections' not in sql
    sql, params = episodes.filter_sql(episodes.Filters(project='Wid', since=None, corrected=True))
    assert 'e.corrections > 0' in sql
    assert any('wid' in str(p).lower() for p in params)


def test_format_line_marker() -> None:
    row = episodes_cmd.EpisodeRow(
        id=7,
        started_at=datetime(2026, 12, 1, 10, 5, tzinfo=UTC),
        source='claude',
        host='h',
        project=None,
        turns=3,
        tool_calls=2,
        corrections=1,
        ask_text='do it',
    )
    assert episodes_cmd.format_line(row) == '7 2026-12-01 10:05 claude h - 3t 2c corrected do it'
    assert episodes_cmd.format_line(row, ' [text]') == '7 2026-12-01 10:05 claude h - 3t 2c corrected [text] do it'
    plain = replace(row, corrections=0)
    assert episodes_cmd.format_line(plain, ' [text]') == '7 2026-12-01 10:05 claude h - 3t 2c [text] do it'


def test_show_format(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    corrections_case(db)
    episodes.build(db)
    a, b = eps(db)
    code, out = cmd(capsys, 'show', str(b[0]))
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == f'episode {b[0]}  session sess-abc claude hostA'
    assert lines[1] == 'project ~/code/x'
    assert lines[2].startswith('time 2026-12-01 10:04 → ')
    assert lines[3] == f'prev {a[0]}  next -'
    assert 'ask B' in lines[4:]
    assert '[10:05:00] assistant: reply three' in lines
    sub_at = lines.index('subagents:')
    final_at = next(i for i, line in enumerate(lines) if line.startswith('final:'))
    assert sub_at < final_at
    assert len(lines[sub_at + 1 : final_at]) == 1 and 'agent-1' in lines[sub_at + 1]
    assert 'reply three' in ' '.join(lines[final_at:])
    out_a = cmd(capsys, 'show', str(a[0]))[1]
    assert f'prev -  next {b[0]}' in out_a
    assert '[DENIED]' in out_a


def test_show_full_keeps_newlines_and_flags_interrupts(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    s = mk_session(db, 'full')
    mk_turn(db, s, 0, 'user', 'line one\nline two')
    mk_turn(db, s, 1, 'assistant', 'stop', interrupted=True)
    episodes.build(db)
    (e,) = eps(db)
    full = cmd(capsys, 'show', str(e[0]), '--full')[1]
    assert 'line one\nline two' in full
    assert 'INTERRUPTED' in full


def test_show_unknown_id(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    capsys.readouterr()
    assert cli.main(['episodes', 'show', '999']) == 1
    captured = capsys.readouterr()
    assert 'bdongle episodes: no episode 999' in captured.out + captured.err


def test_show_subagent_lines_name_each_agent(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    uuid = '0b7e5c1a-3f2d-4e6a-9c8b-1d2e3f4a5b6c'
    parent = abc_session(db, uuid)
    for agent in ('a1b2c3', 'd4e5f6'):
        sub = mk_session(db, f'{uuid}/agent-{agent}', parent=parent, started=at(4))
        mk_turn(db, sub, 0, 'assistant', 'x')
    plain = mk_session(db, 'plainid', parent=parent, started=at(4))
    mk_turn(db, plain, 0, 'assistant', 'x')
    episodes.build(db)
    out = cmd(capsys, 'show', str(eps(db)[1][0]))[1].splitlines()
    lines = out[out.index('subagents:') + 1 : next(i for i, line in enumerate(out) if line.startswith('final:'))]
    assert len(lines) == 3
    assert sum('agent-a1b2c3' in line for line in lines) == 1
    assert sum('agent-d4e5f6' in line for line in lines) == 1
    assert sum('plainid' in line for line in lines) == 1
    assert not any(uuid[:8] in line for line in lines)


def test_show_cleans_header_project_and_subagent_id(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    esc = '\x1b[31m'
    parent = mk_session(db, f'sid{esc}x', cwd=f'/home/ryan/{esc}proj', host=f'host{esc}y', source=f'src{esc}w')
    mk_turn(db, parent, 0, 'user', 'ask')
    sub = mk_session(db, f'sid/agent-{esc}z', parent=parent, started=at(0))
    mk_turn(db, sub, 0, 'assistant', 'x')
    episodes.build(db)
    out = cmd(capsys, 'show', str(eps(db)[0][0]))[1]
    assert 'subagents:' in out
    assert '\x1b' not in out
