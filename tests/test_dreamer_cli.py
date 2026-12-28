"""Use disposable databases for Dreamer, including connection and upgrade failures."""

import urllib.request
from unittest.mock import Mock

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, dream
from brain_dongle import db as database
from tests.conftest import schema_url


def test_snapshot_has_no_writes_or_model_calls_and_watch_skips_history(db, cli_env, monkeypatch, capsys):
    cli_env.config.write_text('llm_model="demo"\n')
    denied = Mock(side_effect=AssertionError('viewer tried to run work'))
    monkeypatch.setattr(urllib.request, 'urlopen', denied)
    monkeypatch.setattr(database, 'migrate', denied)
    monkeypatch.setattr(dream, 'run', denied)
    connect = database.connect
    readers = []

    def reader(*a, **kw):
        conn = connect(*a, **kw)
        readers.append(conn)
        return conn

    monkeypatch.setattr(database, 'connect', reader)
    db.execute("""insert into dream_runs(status,model,prompt_version,finished_at)
                values ('ok','synthetic','p1',now())""")
    with monkeypatch.context() as patch:
        patch.setattr(dream, 'ready_count', denied)
        patch.setattr(dream, 'repeat_rate', denied)
        assert cli.main(['dreamer']) == 0
        assert cli.main(['dreamer', 'activity', '--plain']) == 0

    def ready(conn, model, now):
        assert model == 'demo'
        assert conn.execute('show transaction_read_only').fetchone() == ('on',)
        assert conn.execute('show transaction_isolation').fetchone() == ('repeatable read',)
        assert conn.execute(
            "select count(*) from pg_locks where pid=pg_backend_pid() and locktype='advisory'"
        ).fetchone() == (0,)
        return 12345

    monkeypatch.setattr(dream, 'ready_count', ready)
    assert cli.main(['dreamer', 'morning']) == 0
    result = capsys.readouterr()
    assert '12345 ready' in result.out and '0 repeats / 0 corrections' in result.out
    assert all(word not in result.out for word in ('%', 'Space', 'Quit', '\033', 'DEMO'))
    assert result.err == ''
    assert len(readers) == 3 and all(conn.closed for conn in readers)
    assert db.execute('select status,recapped_at from dream_runs').fetchall() == [('ok', None)]
    denied.assert_not_called()


def test_morning_seven_newest_finished_runs_and_skips_once(db, cli_env, capsys):
    db.execute("""insert into dream_runs(model,prompt_version,status,finished_at,reflected)
        select 'fake','v1','ok',now(),n from generate_series(1,9) n""")
    db.execute(
        """update dream_runs set progress=%s, reported_at=now() where id=9""",
        (Jsonb({'processed': 9, 'screen_skipped': 2, 'final': True, 'planned': 9}),),
    )
    db.execute("insert into dream_runs(model,prompt_version,status) values ('synthetic','p2','running')")
    assert cli.main(['dreamer', 'morning', '--plain']) == 0
    result = capsys.readouterr()
    assert [line.split()[-2] for line in result.out.splitlines() if ' processed' in line] == list('9876543')
    assert 'unavailable' in result.out and 'running' not in result.out
    db.execute('delete from dream_runs where id=10')
    assert cli.main(['dreamer', 'watch', '--plain']) == 0
    text = capsys.readouterr().out
    assert '9 / 9 processed' in text and '7 reflected' in text and '2 screen skips' in text


def test_previous_worker_interrupted_never_claims_zero(db, cli_env, capsys):
    db.execute("""insert into dream_runs(model,prompt_version,status,finished_at,error)
        values ('demo','v1','failed',now(),'interrupted')""")
    assert cli.main(['dreamer', '--plain']) == 0
    text = capsys.readouterr().out
    assert 'Interrupted' in text and 'unknown' in text and '0 processed' not in text


def test_missing_migration_is_actionable_and_never_applied(fresh_db, fresh_schema, monkeypatch, capsys):
    monkeypatch.setenv('BDONGLE_DATABASE_URL', schema_url(fresh_schema))
    fresh_db.execute("delete from schema_migrations where version='0039_lesson_holds'")
    assert cli.main(['dreamer', 'activity', '--plain']) == 1
    result = capsys.readouterr()
    assert 'bdongle db migrate' in result.err and not result.out
    assert not fresh_db.execute("select 1 from schema_migrations where version='0039_lesson_holds'").fetchall()


@pytest.mark.parametrize('failure', ['config', 'database'])
def test_plain_error_does_not_expose_input_or_retry(cli_env, monkeypatch, capsys, failure):
    connect = Mock(side_effect=psycopg.OperationalError('private-synthetic'))
    monkeypatch.setattr(database, 'connect', connect)
    if failure == 'config':
        cli_env.config.write_text('database_url = ["private-synthetic"]')
    assert cli.main(['dreamer', '--plain']) == 1
    result = capsys.readouterr()
    assert not result.out and result.err and 'private-synthetic' not in result.err
    assert connect.call_count == int(failure == 'database')


def test_lost_database_keeps_last_frame_and_reconnects(db, cli_env, monkeypatch):
    from functools import partial

    from brain_dongle import dreamer
    from brain_dongle.commands.dreamer import snapshot

    connect = database.connect
    db.execute("insert into dream_runs(model,prompt_version,status) values ('demo','p1','running')")
    app = dreamer.Viewer(partial(snapshot, plain=False))
    app.refresh()
    original = app.frame
    assert 'Progress unavailable' in original.plain('watch')
    with monkeypatch.context() as patch:
        patch.setattr(database, 'connect', Mock(side_effect=psycopg.OperationalError('secret')))
        app.refresh()
        assert app.frame is original and 'Out of date' in app.error and 'secret' not in app.error
    with connect(cli_env.url) as writer:
        writer.execute("update dream_runs set status='ok',finished_at=now(),reflected=12")
    app.refresh()
    assert not app.error and '12 processed' in app.frame.plain('watch')


def test_refresh_does_not_mix_history_with_later_queue(db, cli_env, monkeypatch):
    from brain_dongle.commands.dreamer import snapshot
    from tests.test_reflect import seed

    cli_env.config.write_text('llm_model="demo"\n')
    original = dream.ready_count

    def add_before_count(reader, model, now):
        seed(db, ['synthetic test'])
        db.execute("update episodes set ended_at=now()-interval '2 days'")
        return original(reader, model, now)

    with monkeypatch.context() as patch:
        patch.setattr(dream, 'ready_count', add_before_count)
        assert '0 ready' in snapshot('morning', plain=True).plain('morning')
    assert '1 ready' in snapshot('morning', plain=True).plain('morning')
