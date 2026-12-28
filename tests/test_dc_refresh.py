"""Refresh only disposable synthetic archives."""

import re
import resource
from time import perf_counter
from unittest.mock import Mock

import psycopg
import pytest

from brain_dongle import cli, config, db, practice_cases
from tests.test_sr_collect import seed_calls


def test_fixed_summary_only(cli_env, capsys):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update sessions set source='private-source' where source='claude'")
        conn.execute("update tool_calls set output='private-result'")
        conn.execute(
            'update tool_calls set name=\'exec\', input=\'{"text":"tools.exec_command(args)"}\' '
            "where source_call_id='call-a'"
        )
        assert cli.main(['lab', 'collect', '--summary', '--dry-run']) == 0
        preview = capsys.readouterr()
        assert conn.execute('select count(*) from practice_case_outcomes').fetchone() == (0,)
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)
        assert cli.main(['lab', 'collect', '--summary']) == 0
        assert capsys.readouterr() == preview
        assert not preview.err
        assert re.fullmatch(r'([a-z_]+: [0-9]+\n)+', preview.out)
        assert 'new: 2\n' in preview.out and 'wrappers: 1\n' in preview.out
        conn.execute('update tool_calls set input=\'{"cmd":"private-command"}\' where source_call_id=\'call-b\'')
        assert cli.main(['lab', 'collect', '--summary']) == 0
        conflict = capsys.readouterr()
        assert re.fullmatch(r'([a-z_]+: [0-9]+\n)+', conflict.out)
        assert 'conflict: 1\n' in conflict.out and not conflict.err
        assert cli.main(['lab', 'collect']) == 0
        normal = capsys.readouterr().out
        assert 'source:private-source' in normal and 'conflict case:' in normal


@pytest.mark.parametrize(('module', 'name'), [(config, 'load'), (db, 'connect'), (practice_cases, 'collect')])
def test_summary_hides_failures(cli_env, capsys, monkeypatch, module, name):
    monkeypatch.setattr(module, name, Mock(side_effect=RuntimeError('/demo/private private-command')))
    assert cli.main(['lab', 'collect', '--summary']) == 1
    result = capsys.readouterr()
    assert not result.out and result.err == 'Practice collection failed.\n'


def test_overlapping_collectors_serialize(cli_env):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as first, db.connect(cli_env.url) as second:
        assert practice_cases.collect(first, False)[0]['new'] == 3
        with first.transaction():
            assert practice_cases.collect(first, False)[0]['new'] == 0
            second.execute("set lock_timeout = '200ms'")
            with pytest.raises(psycopg.errors.LockNotAvailable, match='lock timeout'):
                practice_cases.collect(second, True, summary=True)
        assert practice_cases.collect(second, False, summary=True)[0]['new'] == 0


def test_recover_after_failure(cli_env, monkeypatch, capsys):
    seed_calls(cli_env)
    snapshot = practice_cases.Call.snapshot

    def interrupt(call, category):
        if call.call == 'call-b':
            raise RuntimeError('private-call')
        return snapshot(call, category)

    with monkeypatch.context() as patch:
        patch.setattr(practice_cases.Call, 'snapshot', interrupt)
        assert cli.main(['lab', 'collect', '--summary']) == 1
        assert capsys.readouterr().err == 'Practice collection failed.\n'
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)
        assert practice_cases.collect(conn, False, summary=True)[0]['new'] == 3


def test_large_refresh_and_late_call(cli_env):
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "insert into approval_hosts(host,credential_hash,enrolled_at) values ('demo','synthetic',now()-interval '1 day')"
        )
        conn.execute(
            """
            insert into tool_calls(turn_id,source,source_call_id,name,input,file_version_id,ts)
            select turn_id,source,'action-'||n,'exec_command',
                   jsonb_build_object('cmd','echo synthetic-'||n,'workdir','/demo'),file_version_id,now()
              from generate_series(1,5000) n cross join tool_calls where source_call_id='call-b'
            """
        )
        conn.execute(
            """
            insert into decision_events(host, kind, source_id, snapshot, fingerprint)
            select 'demo','approval','unmatched-'||n,
                   jsonb_build_object('request_id','unmatched-'||n,'session_id','codex-session',
                            'command','echo synthetic-'||n,'cwd','/demo','turn_id','turn-'||n), 'fixture'
              from generate_series(1,500) n
            """
        )

        def refresh():
            start = perf_counter()
            counts, ids, conflicts = practice_cases.collect(conn, False, summary=True)
            elapsed = perf_counter() - start
            print(f'{elapsed:.2f}s, process peak RSS {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss} KiB')
            assert not ids and not conflicts
            return counts

        assert refresh()['new'] == 5503
        conn.execute('create temp table initial as select id, xmin as version from practice_cases')
        conn.execute(
            'create temp table outcomes as select case_id,fingerprint,xmin as version from practice_case_outcomes'
        )
        assert refresh()['new'] == 0
        conn.execute(
            """
            insert into tool_calls(turn_id,source,source_call_id,name,input,file_version_id,ts)
            select turn_id, source, 'late', name, input, file_version_id, now()-interval '3 days'
              from tool_calls where source_call_id='call-a'
            """
        )
        assert refresh()['new'] == 1
        assert conn.execute(
            'select count(*) from practice_cases p join initial i on i.id=p.id and i.version=p.xmin'
        ).fetchone() == (5503,)
        assert conn.execute(
            'select count(*) from practice_case_outcomes p join outcomes i using(case_id,fingerprint) where i.version=p.xmin'
        ).fetchone() == (5003,)


def test_project_conflict_keeps_observation_separate(cli_env):
    from tests.test_sr_tag import seed, seed_report

    seed(cli_env)
    seed_report(cli_env)
    with db.connect(cli_env.url) as conn:
        assert practice_cases.collect(conn, True)[0]['unmatched_reports'] == 0
        conn.execute("""update practice_cases set evidence=jsonb_set(evidence,'{input,project}','"/demo"')
                        where id='case-0'""")
        assert practice_cases.collect(conn, False)[0]['unmatched_reports'] == 1
        assert conn.execute("select count(*) from practice_cases where origin='observation'").fetchone() == (1,)


@pytest.mark.parametrize('extra', ['{"wrapper":"private-script"}', '{"kind":"unknown"}', '{"client":"claude"}'])
def test_malformed_hook_does_not_link(cli_env, extra):
    from tests.test_sr_tag import seed, seed_report

    seed(cli_env)
    seed_report(cli_env)
    with db.connect(cli_env.url) as conn:
        assert practice_cases.collect(conn, True)[0]['unmatched_reports'] == 0
        conn.execute("update decision_events set snapshot=snapshot || %s::jsonb where kind='approval'", (extra,))
        assert practice_cases.collect(conn, False)[0]['unmatched_reports'] == 1


def test_hook_client_must_agree_with_archive(cli_env):
    from tests.test_sr_tag import seed, seed_report

    seed(cli_env)
    seed_report(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("""update practice_cases set evidence=jsonb_set(evidence,'{scope,client_id}','"demo"')
                        where id='case-0'""")
        conn.execute("""update decision_events set snapshot=snapshot || '{"client_id":"demo"}'::jsonb""")
        assert practice_cases.collect(conn, True)[0]['unmatched_reports'] == 0
        conn.execute("""update decision_events set snapshot=snapshot || '{"client_id":"other"}'::jsonb""")
        assert practice_cases.collect(conn, True)[0]['unmatched_reports'] == 1
