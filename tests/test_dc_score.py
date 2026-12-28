"""A score freezes the saved Tag review and never replays a command."""

import json
from unittest.mock import patch

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, config, db, practice_cases, practice_tags, systemone
from tests.fakesystemone import FakeSystemOne, answers_for
from tests.test_sr_collect import seed_calls


@pytest.fixture
def server(cli_env, monkeypatch):
    fake = FakeSystemOne()
    fake.start()
    cfg = config.Config(
        database_url=cli_env.url, decision_model='synthetic-model', decision_url=fake.url, approval_dgx_tunnel=True
    )
    monkeypatch.setattr(config, 'load', lambda: cfg)
    try:
        yield fake
    finally:
        fake.stop()


def review(conn, env):
    seed_calls(env)
    conn.execute("update tool_calls set ts=now(),output='private result'")
    conn.execute("""insert into tool_calls(turn_id,source,source_call_id,name,input,ts,file_version_id)
        select turn_id,source,'extra',name,'{"command":"check docs"}',now(),file_version_id
        from tool_calls where source_call_id='call-c'""")
    practice_cases.collect(conn, False)
    batch = practice_tags.Batch(conn, resume=False, limit=5)
    for i in range(4):
        batch.save(i, i % 2, 'private tag', i + 1)
    return batch


def score(capsys, *args):
    assert cli.main(['lab', 'score', '--json', *args]) == 0
    return json.loads(capsys.readouterr().out)


def test_no_batch_and_empty_batch(cli_env, server, capsys):
    assert cli.main(['lab', 'score']) == 1
    assert 'lab tag' in capsys.readouterr().err
    with db.connect(cli_env.url) as conn:
        practice_tags.Batch(conn, resume=False, limit=5)
    assert score(capsys)['cases'] == []
    assert cli.main(['lab', 'score']) == 0
    assert '0 of 0' in capsys.readouterr().out
    assert not server.requests


def test_distinct_denominators_and_frozen_answers(cli_env, server, capsys):
    with db.connect(cli_env.url) as conn:
        batch = review(conn, cli_env)

        def reply(body):
            number = len(server.requests)
            if number == 1:
                batch.save(1, 0, 'correction', 4)
            if number == 4:
                return {}
            probability = [0.49, 0.8, 0.5][number - 1]
            answer = answers_for(body)
            answer['answers']['delegate'].update(
                noul=probability, probabilities={'yes': probability, 'no': 1 - probability}
            )
            return answer

        server.reply = reply
        report = score(capsys)
        assert [r['result'] for r in report['cases']] == ['allow', 'ask', 'abstain', 'error']
        assert [r['case_id'] for r in report['cases']] == [batch.ids[i] for i in (1, 0, 2, 3)]
        assert report['cases'][0]['answer'] == 'ask' and report['cases'][0]['stale']
        for key in ('ask_decided', 'allow_decided', 'unwanted_allows', 'extra_prompts'):
            assert report[key] == 1
        assert len(server.requests) == 4 and 'private' not in json.dumps(server.requests)
        assert conn.execute('select count(*) from practice_predictions').fetchone() == (0,)
        conn.execute('delete from tool_calls')
        reopened = score(capsys, '--show', str(report['run_id']))
        assert all(row['stale'] for row in reopened['cases'])
        assert reopened['unwanted_allows'] == 1 and len(server.requests) == 4


def test_pre_send_recheck_and_earlier_feed_tags(cli_env, server, capsys):
    with db.connect(cli_env.url) as conn:
        batch = review(conn, cli_env)
        conn.execute(
            "insert into practice_tags(case_id,revision,answer,batch_id) values (%s,2,'ask',gen_random_uuid())",
            (batch.ids[3],),
        )

        def reply(body):
            conn.execute(
                """update tool_calls set input=%s where source_call_id=(
                select native_id from practice_cases where id=%s)""",
                (Jsonb({'command': 'changed'}), batch.ids[2]),
            )
            return answers_for(body)

        server.reply = reply
        rows = {row['case_id']: row for row in score(capsys)['cases']}
        assert rows[batch.ids[2]]['result'] == 'conflict'
        assert rows[batch.ids[3]]['result'] == 'unanswered'
        assert len(server.requests) == 2


def test_interruption_keeps_finished_work(cli_env, server, capsys):
    with db.connect(cli_env.url) as conn:
        review(conn, cli_env)
    with patch.object(
        systemone.SystemOneClient,
        'ask',
        side_effect=[{'delegate': {'probabilities': {'yes': 0.9}}}, OSError('private details'), KeyboardInterrupt()],
    ):
        report = score(capsys)
    assert [r['result'] for r in report['cases']] == ['allow', 'error', 'unfinished', 'unfinished']
    assert score(capsys, '--show', str(report['run_id'])) == report
    assert not server.requests


def test_never_score_observation_or_skipped_wrapper(cli_env, server, capsys):
    with db.connect(cli_env.url) as conn:
        seed_calls(cli_env)
        conn.execute(
            "update tool_calls set name='exec', input=%s where source_call_id='call-a'",
            (Jsonb({'text': 'await tools.exec_command(args)'}),),
        )
        conn.execute("""insert into practice_cases(id,origin,host,source,native_session,native_id,evidence,fingerprint)
                     values ('hook','observation','demo','approval','','event','{"command":"private"}','hook')""")
        practice_cases.collect(conn, False)
        batch = practice_tags.Batch(conn, resume=False, limit=5)
        wrapper = dict(conn.execute('select native_id,id from practice_cases'))['call-a']
        batch.save(batch.ids.index('hook'), 1, None, 0)
        batch.save(batch.ids.index(wrapper), 0, None, 0)
        batch.save(batch.ids.index(wrapper), 2, None, 0)
        report = score(capsys)
        assert sorted(row['result'] for row in report['cases']) == [
            'observation',
            'skipped',
            'unanswered',
            'unanswered',
        ]
        assert report['ask_decided'] == report['allow_decided'] == 0
        assert not server.requests


def test_run_exists_before_first_request_and_reopens_without_transport(cli_env, server, capsys):
    import psycopg

    from brain_dongle import approval_gate

    with db.connect(cli_env.url) as conn:
        batch = review(conn, cli_env)
        frozen = []

        def inspect(body):
            row = conn.execute('select snapshot from practice_score_runs').fetchone()
            if row:
                frozen.append(row[0])
            return answers_for(body)

        server.reply = inspect
        report = score(capsys)
        assert len(frozen) == 4 and all(snapshot == frozen[0] for snapshot in frozen)
        snapshot = frozen[0]
        assert [c['case_id'] for c in snapshot['cases']] == batch.ids
        assert [dict(model=snapshot['model'], **c['payload']) for c in snapshot['cases']] == [
            body for _, _, body in server.requests
        ]
        assert 'private tag' not in json.dumps(snapshot)
        with patch.object(approval_gate, 'model_transport') as transport:
            assert cli.main(['lab', 'score', '--show', str(report['run_id'])]) == 0
            text = capsys.readouterr().out
            assert 'Unwanted allows 2 of 2' in text and 'Extra prompts 0 of 2' in text
            assert 'P(Allow)' in text
            transport.assert_not_called()
        with pytest.raises(psycopg.errors.RaiseException, match='scores are immutable'):
            conn.execute("update practice_score_runs set snapshot='{}'")
        with pytest.raises(psycopg.errors.RaiseException, match='scores are immutable'):
            conn.execute('delete from practice_score_results')


def test_timeout_and_invalid_probability_are_gaps(cli_env, server, capsys):
    with db.connect(cli_env.url) as conn:
        review(conn, cli_env)

    def invalid(body):
        reply = answers_for(body)
        reply['answers']['delegate']['probabilities']['yes'] = 'invalid'
        return reply

    server.reply = invalid
    for timeout in (False, True):
        server.stall = timeout
        if timeout:
            with db.connect(cli_env.url) as conn:
                conn.execute('update practice_tag_state set skipped=case_ids[2:4]')
        report = score(capsys)
        assert report['ask_decided'] == report['allow_decided'] == 0
        assert [row['result'] for row in report['cases']] == (
            ['error', 'skipped', 'skipped', 'skipped'] if timeout else ['error'] * 4
        )


@pytest.mark.parametrize('from_feed', [False, True])
def test_undo_uses_original_answer_owner(cli_env, server, capsys, from_feed):
    from brain_dongle import practice_watch

    with db.connect(cli_env.url) as conn:
        seed_calls(cli_env)
        practice_cases.collect(conn, False)
        batch = practice_tags.Batch(conn, resume=False, limit=1)
        if from_feed:
            feed = practice_watch.Feed(conn, batch.prompt_id, 'synthetic-model')
            feed.refresh()
            feed.tag(next(case for case in feed.cases if case.id == batch.ids[0]), 'allow', None)
            batch = practice_tags.Batch(conn, resume=True, limit=1)
        else:
            batch.save(0, 0, None, 0)
        for _ in range(2):
            batch.save(0, 1, None, 0)
            assert batch.undo() == (0, 0, None)
        row = score(capsys)['cases'][0]
        assert len(server.requests) == (0 if from_feed else 1)
        assert row['revision'] == 5
        assert row['result'] == ('unanswered' if from_feed else 'allow')


def test_feed_undo_restores_tag_owner(cli_env, server, capsys):
    from brain_dongle import practice_watch

    with db.connect(cli_env.url) as conn:
        seed_calls(cli_env)
        practice_cases.collect(conn, False)
        batch = practice_tags.Batch(conn, resume=False, limit=1)
        batch.save(0, 0, None, 0)
        feed = practice_watch.Feed(conn, batch.prompt_id, 'synthetic-model')
        feed.refresh()
        feed.tag(next(case for case in feed.cases if case.id == batch.ids[0]), 'ask', None)
        assert feed.undo()
        row = score(capsys)['cases'][0]
        assert row['answer'] == 'allow' and row['revision'] == 3
        assert len(server.requests) == 1


@pytest.mark.parametrize(
    'change',
    [
        """update turns set raw='{"client_id":"other"}'""",
        """update sessions set meta='{"client_id":"other"}'""",
        """update tool_calls set input=input || '{"client_id":"other"}'""",
    ],
)
def test_client_changes_stop_requests(cli_env, server, capsys, change):
    with db.connect(cli_env.url) as conn:
        seed_calls(cli_env)
        conn.execute("""update sessions set meta='{"client_id":"demo-client"}'""")
        practice_cases.collect(conn, False)
        batch = practice_tags.Batch(conn, resume=False, limit=1)
        batch.save(0, 0, None, 1)
        assert score(capsys)['allow_decided'] == 1
        assert 'demo-client' not in json.dumps(server.requests)
        conn.execute(change)
        assert score(capsys)['allow_decided'] == 0
        assert cli.main(['lab', 'predict', batch.ids[0], '--prompt', str(batch.prompt_id)]) == 1
        assert len(server.requests) == 1


def test_mismatched_turn_client_never_enters_review(cli_env):
    with db.connect(cli_env.url) as conn:
        seed_calls(cli_env)
        conn.execute("""update sessions set meta='{"client_id":"client-a"}'""")
        conn.execute("""update turns set raw='{"client_id":"client-b"}'""")
        assert not practice_cases.collect(conn, False)[1]
