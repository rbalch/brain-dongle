"""Archive examples use disposable PostgreSQL only."""

import json

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, db, practice_cases
from tests.test_sr_collect import seed_calls

WRAPPER = (
    'const task = "lint"\n'
    'if (ready) await tools \n . exec_command ({cmd: task})\n'
    'await tools.shell_command({command: "make test"})'
)


def change(conn, name, value):
    conn.execute(
        "update tool_calls set name=%s,input=%s where source_call_id='call-a'",
        (
            name,
            Jsonb(value),
        ),
    )


def test_wrapper_private_and_immutable(cli_env, capsys):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        change(conn, 'functions.exec', {'text': WRAPPER, 'kind': 'direct'})
        conn.execute("update sessions set git_branch='topic' where source='codex'")
        conn.execute("update tool_calls set output='later' where source_call_id='call-a'")
        counts, ids, _ = practice_cases.collect(conn, True)
        assert counts['new'] == 3
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)
        assert practice_cases.collect(conn, False) == (counts, ids, [])
        assert practice_cases.collect(conn, False)[0]['new'] == 0
        cases = dict(conn.execute('select native_id,id from practice_cases'))
        ident = cases['call-a']
        assert cli.main(['lab', 'show', ident]) == 0
        case = json.loads(capsys.readouterr().out)
        evidence = case['evidence']
        assert evidence['kind'] == 'wrapper'
        assert evidence['input']['wrapper'] == WRAPPER
        assert 'command' not in evidence['input']
        assert 'later' not in json.dumps(evidence['input'])
        assert evidence['scope'] == {'session_cwd': '/synthetic/repo/nested', 'branch': 'topic'}
        assert cli.main(['lab', 'show', cases['call-b']]) == 0
        assert 'tools.shell_command' not in capsys.readouterr().out
        for name, value in (
            ('exec', {'text': WRAPPER + ' '}),
            ('functions.exec', {'text': 'text(1)'}),
            ('functions.exec', {'text': None}),
            ('shell_command', {'command': 'pwd'}),
        ):
            change(conn, name, value)
            assert practice_cases.collect(conn, False)[2] == [ident]
        assert conn.execute('select evidence from practice_cases where id=%s', (ident,)).fetchone() == (evidence,)


@pytest.mark.parametrize(
    ('name', 'value', 'counter'),
    [
        ('functions.exec_command', {'cmd': 'echo synthetic'}, 'new'),
        ('functions.shell_command', {'command': 'echo synthetic'}, 'new'),
        ('exec', {'text': 'tools.exec_command({cmd: "x"})'}, 'new'),
        ('exec', {'text': 'tools.shell_command (args)'}, 'new'),
        ('exec', {'text': '// tools.exec_command(\n/* tools.shell_command( */'}, 'other_wrappers'),
        ('exec', {'text': '"escaped \\" tools.exec_command("'}, 'other_wrappers'),
        ('exec', {'text': "'tools.exec_command('"}, 'other_wrappers'),
        ('exec', {'text': '`tools.exec_command(`'}, 'other_wrappers'),
        ('functions.exec', {'text': 'moretools.exec_command({})'}, 'other_wrappers'),
        ('exec', {'text': 'const run = tools.exec_command; await run(args)'}, 'other_wrappers'),
        ('exec', {'text': 4}, 'unresolved'),
        ('exec', {'text': WRAPPER, 'cmd': 'mixed'}, 'unresolved'),
        ('exec_command', {'cmd': 'mixed', 'wrapper': WRAPPER}, 'unresolved'),
        ('exec_command', {'cmd': ' \n\t'}, 'unresolved'),
        ('functions.request_user_input_async', {}, 'questions'),
        ('Bash', {'command': 'false'}, 'unsupported'),
    ],
)
def test_classification(cli_env, name, value, counter):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        change(conn, name, value)
        counts, ids, _ = practice_cases.collect(conn, False)
        assert counts[counter] == (3 if counter == 'new' else 1)
        assert len(ids) == (3 if counter == 'new' else 2)


@pytest.mark.parametrize(
    'argument',
    [
        {'client': 'pi'},
        {'source': 'claude'},
        {'host': 'other'},
        {'project': '/synthetic/repo-other'},
        {'project': '/synthetic/repo/../repo'},
        {'tool': 'exec'},
        {'workdir': ['secret']},
        {'description': {'cmd': 'bad'}},
    ],
)
def test_mixed_scope(cli_env, argument):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        change(conn, 'exec_command', {'cmd': 'pwd', 'workdir': '/synthetic/repo/nested', **argument})
        counts, _, _ = practice_cases.collect(conn, False)
        assert counts['unresolved'] == 1
        assert conn.execute("select id from practice_cases where native_id='call-a'").fetchone() is None


@pytest.mark.parametrize(
    'sql',
    [
        'update sessions set meta=\'{"project":"/other"}\' where source=\'codex\'',
        'update sessions set meta=\'{"client":"claude"}\' where source=\'codex\'',
        "update file_versions set host='other' where source='codex'",
        "update file_versions set source='pi' where source='codex'",
        "update file_versions set rel_path='new-secret' where source='codex'",
        "update turns set role='user' where source='codex'",
        "update turns set source='pi' where source='codex'",
        "update turns set source_turn_id='new-turn' where source_turn_id='codex-turn-0'",
        "update sessions set cwd='/other' where source='codex'",
        "update tool_calls set source='pi' where source_call_id='call-a'",
        "update tool_calls set name='functions.exec_command' where source_call_id='call-a'",
        "update practice_cases set evidence=evidence #- '{input,tool}' where native_id='call-a'",
        "delete from tool_calls where source_call_id='call-a'",
    ],
)
def test_revalidate_pinned_source(cli_env, sql):
    from brain_dongle.practice_archive import current

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        practice_cases.collect(conn, False)
        row = conn.execute("select id from practice_cases where native_id='call-a'").fetchone()
        assert row and current(conn, row[0]) == 'direct'
        conn.execute(sql)
        assert current(conn, row[0]) in ('conflict', 'missing')


def test_legacy_direct_keeps_fingerprint(cli_env):
    from brain_dongle.practice_archive import current, digest

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        ident = digest(['archive', 'demo', 'codex', 'codex-session', 'call-a'])
        request = {'command': 'pwd', 'description': None, 'cwd': '/synthetic/repo/nested', 'time': None}
        evidence = {
            'input': request,
            'scope': {'branch': 'unknown', 'session_cwd': '/synthetic/repo/nested'},
            'provenance': {'turn': 'codex-turn-0'},
        }
        fingerprint = digest({'input': request, 'turn': 'codex-turn-0'})
        conn.execute(
            'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint)'
            " values (%s,'archive','demo','codex','codex-session','call-a',%s,%s)",
            (ident, Jsonb(evidence), fingerprint),
        )
        counts, _, conflicts = practice_cases.collect(conn, False)
        assert counts['duplicate'] == 1 and not conflicts
        assert current(conn, ident) == 'direct'
        assert conn.execute('select evidence,fingerprint from practice_cases where id=%s', (ident,)).fetchone() == (
            evidence,
            fingerprint,
        )


@pytest.mark.parametrize(
    'evidence',
    [
        {'kind': 'direct', 'input': {'command': 'pwd'}},
        {'kind': 'direct', 'input': {'command': 'pwd', 'tool': 'Bash'}},
        {'kind': 'direct', 'input': {'command': 'pwd', 'tool': 'exec'}},
        {'kind': 'direct', 'input': {'command': 'pwd', 'tool': 'exec_command', 'wrapper': WRAPPER}},
        {'kind': 'unknown', 'input': {'command': 'pwd', 'tool': 'exec_command'}},
        {'kind': 'wrapper', 'input': {'wrapper': 'text(1)', 'tool': 'exec'}},
        {'kind': 'wrapper', 'input': {'wrapper': WRAPPER, 'tool': 'exec', 'command': None}},
        {'kind': 'wrapper', 'input': {'wrapper': WRAPPER, 'tool': 'exec_command'}},
    ],
)
def test_mixed_or_invalid_shapes(evidence):
    from brain_dongle.practice_archive import kind

    assert kind('archive', evidence, 'codex') is None
