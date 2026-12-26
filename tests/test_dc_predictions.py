"""Private code must never reach prediction, including through retries or Feed."""

from unittest.mock import Mock, patch

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import approval_gate, config, db, practice_comparison, practice_prompts, practice_watch, systemone
from tests.test_sr_tag import seed

WRAPPER = {'kind': 'wrapper', 'input': {'tool': 'exec', 'wrapper': 'await tools.exec_command(args)'}}


@pytest.mark.parametrize(
    'evidence',
    [
        WRAPPER,
        {'input': {'wrapper': 'private', 'command': 'mixed'}},
        {'kind': 'direct', 'input': {'command': 'mixed', 'tool': 'functions.exec'}},
        {'kind': 'direct', 'input': {'command': 'pwd', 'tool': 'Bash'}},
        {'kind': 'other', 'input': {'command': 'unknown'}},
        {'kind': None, 'input': {'command': 'bad'}},
        {'input': {'command': '  '}},
        {'input': {'command': 'pwd', 'cwd': {'wrapper': 'private'}}},
        {'input': None},
    ],
)
def test_refuse_before_transport_and_prediction_write(cli_env, evidence):
    seed(cli_env)
    cfg = config.Config(decision_model='demo')
    with (
        db.connect(cli_env.url) as conn,
        patch.object(approval_gate, 'model_transport') as transport,
        patch.object(systemone, 'SystemOneClient') as model,
    ):
        version = practice_prompts.baseline(conn)
        conn.execute("update practice_cases set evidence=%s where id='case-0'", (Jsonb(evidence),))
        for retry in (False, True):
            assert not practice_prompts.predict(conn, cfg, 'case-0', version, retry, quiet=True)
        transport.assert_not_called()
        model.assert_not_called()
        assert conn.execute('select count(*) from practice_predictions').fetchone() == (0,)


def test_wrapper_does_not_consume_comparison_limit(cli_env):
    seed(cli_env)
    with db.connect(cli_env.url) as conn, patch.object(approval_gate, 'model_transport') as transport:
        old = practice_prompts.baseline(conn)
        new = practice_prompts.save(conn, 'Review this change.', old)
        conn.execute("update practice_cases set evidence=%s where id='case-0'", (Jsonb(WRAPPER),))
        conn.execute("""insert into practice_tags(case_id,revision,answer,created_at)
                     values ('case-0',1,'allow',now()), ('case-1',1,'ask',now()-interval '1 hour')""")
        _, snapshot = practice_comparison.create(conn, config.Config(decision_model='demo'), old, new, 1)
        assert [c['id'] for c in snapshot['cases']] == ['case-1']
        assert transport.call_count == 2


def test_feed_refuses_wrapper_before_worker_start(cli_env, monkeypatch):
    import curses

    seed(cli_env)
    screen = Mock()
    screen.getmaxyx.return_value = (24, 80)
    for name in ('set_escdelay', 'curs_set', 'has_colors'):
        monkeypatch.setattr(curses, name, Mock(return_value=False))
    with db.connect(cli_env.url) as conn:
        version = practice_prompts.baseline(conn)
        conn.execute("update practice_cases set evidence=%s where id='case-0'", (Jsonb(WRAPPER),))
    with patch('concurrent.futures.ThreadPoolExecutor') as worker:
        feed = practice_watch.session(config.Config(database_url=cli_env.url), version, screen)
        try:
            assert next(feed)[2].focus == 'case-0'
            feed.send('g')
            worker.return_value.submit.assert_not_called()
        finally:
            feed.close()


def test_unchanged_comparisons_stay_current_in_both_formats(cli_env):
    seed(cli_env)
    with db.connect(cli_env.url) as conn, patch.object(approval_gate, 'model_transport'):
        old = practice_prompts.baseline(conn)
        new = practice_prompts.save(conn, 'Review again.', old)
        conn.execute("insert into practice_tags(case_id,revision,answer) values ('case-0',1,'allow')")
        _, report = practice_comparison.create(conn, config.Config(decision_model='demo'), old, new, 1)
        case = report['cases'][0]
        assert not practice_comparison.stale(conn, case)
        assert not practice_comparison.stale(conn, {k: v for k, v in case.items() if k != 'source'})
        conn.execute("update practice_cases set source='pi' where id='case-0'")
        assert practice_comparison.stale(conn, case)


@pytest.mark.parametrize(
    'change',
    [
        """update turns set raw='{"client_id":"other"}'""",
        "update file_versions set host='other' where source='codex'",
        "delete from tool_calls where source_call_id='call-a'",
        "update sessions set host='other' where source='codex'",
    ],
)
def test_legacy_direct_with_a_known_conflict_cannot_predict(cli_env, change):
    from brain_dongle import practice_archive, practice_cases
    from tests.test_sr_collect import seed_calls

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn, patch.object(approval_gate, 'model_transport') as transport:
        practice_cases.collect(conn, False)
        version = practice_prompts.baseline(conn)
        request = {'command': 'pwd', 'description': None, 'cwd': '/synthetic/repo/nested', 'time': None}
        legacy = {
            'input': request,
            'provenance': {'turn': 'codex-turn-0'},
            'scope': {'branch': 'unknown', 'session_cwd': '/synthetic/repo/nested'},
        }
        row = conn.execute(
            """update practice_cases set evidence=%s,fingerprint=%s
                           where native_id='call-a' returning id""",
            (Jsonb(legacy), practice_archive.digest({'input': request, 'turn': 'codex-turn-0'})),
        ).fetchone()
        assert row and practice_archive.current(conn, row[0]) == 'direct'
        conn.execute(change)
        assert practice_archive.current(conn, row[0]) in ('missing', 'conflict')
        assert not practice_prompts.predict(conn, config.Config(decision_model='demo'), row[0], version, True)
        transport.assert_not_called()
