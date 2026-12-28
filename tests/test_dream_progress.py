"""Read worker snapshots via a second connection to a disposable database."""

from datetime import datetime
from threading import Event

import pytest

from brain_dongle import config, db, decision_screen, dream, reflect
from tests.conftest import schema_url
from tests.test_dream import NOW, UNTIL, build, go, queue_remembered, seed_many
from tests.test_lessons import merge


@pytest.fixture
def worker(db):
    env = build(db, replies={})
    try:
        yield env
    finally:
        env.stop()


def snapshot(conn):
    row = conn.execute('select to_jsonb(r) from dream_runs r order by id desc limit 1').fetchone()[0]
    assert row.get('reported_at') and row.get('progress')
    return row


def test_wait_checks_publish_committed_totals_and_exclude_arrivals(worker, cli_env):
    seed_many(worker.db, 3)
    reports = []
    seen = iter([0, 1, 2, None])

    def sleep(seconds):
        assert seconds == 30
        with db.connect(cli_env.url) as reader:
            row = snapshot(reader)
            assert row['reflected'] == 0 and row['status'] == 'running' and row['recapped_at'] is None
            p = row['progress']
            assert p['wait'] == 'spark' and not p['final']
            assert (p['processed'], p['planned'], p['queued'], p['in_flight'], p['unresolved']) == (1, 2, 1, 0, 0)
            reports.append(row['reported_at'])
            if len(reports) == 1:
                seed_many(reader, 1, prefix='late')

    result = go(worker, busy=lambda: next(seen), sleep=sleep, limit=2)
    assert len(reports) == 2 and reports[0] < reports[1]
    assert result.reflected == 2 and result.left == 2
    p = snapshot(worker.db)['progress']
    assert p['final'] and p['wait'] is None and p['reason'] == 'limit'
    assert p['planned'] == p['processed'] == 2
    assert len(p['recent']) <= 4 and 'ask ' not in str(p)


@pytest.mark.parametrize(('limit', 'expected'), [(2, (2, 2, 0)), (None, (3, 2, 1))])
def test_missing_context_only_replaced_from_original_list(worker, monkeypatch, limit, expected):
    first, *_ = seed_many(worker.db, 3)
    load = reflect.load
    monkeypatch.setattr(reflect, 'load', lambda conn, ep: None if ep == first else load(conn, ep))
    go(worker, limit=limit)
    p = snapshot(worker.db)['progress']
    assert (p['planned'], p['processed'], p['unresolved']) == expected
    assert p['queued'] == p['in_flight'] == 0


def test_screen_skips_count_once(worker, monkeypatch):
    a, b = seed_many(worker.db, 2)
    monkeypatch.setattr(decision_screen, 'night_skip', lambda conn, screen, ep, model: ep == a)
    result = go(worker, screen=object())
    p = snapshot(worker.db)['progress']
    assert result.reflected == p['processed'] == 2
    assert p['screen_skipped'] == 1 and p['unresolved'] == 0
    assert worker.db.execute('select episode_id from reflections').fetchall() == [(b,)]


def test_failed_merge_does_not_double_count_and_catch_up_stays_outside_batch(db):
    seed_many(db, 2)
    env = build(db)
    env.llm.replies['merge'] = merge('reinforce', 1)
    env.llm.fail_from = 5
    try:
        with pytest.raises(dream.DreamFailed):
            go(env)
        p = snapshot(db)['progress']
        assert p['planned'] == p['processed'] == 2 and p['unresolved'] == 0
        assert p['reason'] == 'model' and p['failed'] == 1 and p['final']
        env.llm.fail_from = None
        go(env)
        p = snapshot(db)['progress']
        assert p['planned'] == p['processed'] == 0 and p['reinforced'] == 1
        assert {step['stage']: step['count'] for step in p['recent']}['catch_up'] == 1
    finally:
        env.stop()


def test_no_denominator_during_notes_and_time_stop(worker):
    queue_remembered(worker.db)

    def sleep(_):
        p = snapshot(worker.db)['progress']
        assert p['stage'] == 'notes' and p['planned'] is None
        assert datetime.fromisoformat(p['cutoff']) == UNTIL

    times = iter([NOW, UNTIL])
    result = go(worker, busy=lambda: 1, clock=lambda: next(times), until=UNTIL, sleep=sleep)
    assert result.hit_until
    assert snapshot(worker.db)['progress']['reason'] == 'time'


def test_decision_wait_does_not_claim_contention(worker, monkeypatch):
    def run(conn, run_id, nightly, advice, window):
        assert window.wait()
        return False

    def sleep(_):
        p = snapshot(worker.db)['progress']
        assert p['stage'] == 'decision' and p['wait'] == 'metrics' and p['planned'] == 0

    monkeypatch.setattr(dream.decision_night, 'run', run)
    seen = iter([None, 0])
    go(worker, nightly=config.Config(), busy=lambda: next(seen), sleep=sleep)
    assert snapshot(worker.db)['progress']['wait'] is None


def test_interruption_preserves_last_snapshot_and_releases_lock(worker, cli_env):
    seed_many(worker.db, 2)
    seen = iter([0, 1])

    def stop(_):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        go(worker, busy=lambda: next(seen), sleep=stop)
    row = snapshot(worker.db)
    assert row['status'] == 'failed' and row['reflected'] == 1
    assert row['progress']['reason'] == 'interrupted'
    with db.connect(cli_env.url) as reader:
        assert reader.execute(f'select pg_try_advisory_lock({dream.LOCK_KEY_SQL})').fetchone() == (True,)


def test_reporting_error_preserves_reflections_final_save_and_unlock(fresh_db, fresh_schema):
    fresh_db.execute('alter table dream_runs add constraint reject_report check (reported_at is null)')
    seed_many(fresh_db, 2)
    env = build(fresh_db, replies={})
    try:
        result = go(env)
        assert result.reflected == 2 and result.status == 'ok'
        assert fresh_db.execute('select status, reflected, progress from dream_runs').fetchall() == [('ok', 2, None)]
        assert fresh_db.execute('select count(*) from reflections').fetchone() == (2,)
        with db.connect(schema_url(fresh_schema)) as reader:
            assert reader.execute(f'select pg_try_advisory_lock({dream.LOCK_KEY_SQL})').fetchone() == (True,)
    finally:
        env.stop()


def test_batch_accounts_for_active_requests_during_a_wait(worker, monkeypatch, cli_env):
    seed_many(worker.db, 2)
    finish = Event()
    original = reflect.reflect

    def blocked(*args):
        assert finish.wait(timeout=5)
        return original(*args)

    def sleep(_):
        try:
            with db.connect(cli_env.url) as conn:
                p = snapshot(conn)['progress']
                assert (p['processed'], p['in_flight'], p['queued'], p['unresolved']) == (0, 1, 1, 0)
        finally:
            finish.set()

    monkeypatch.setattr(reflect, 'reflect', blocked)
    seen = iter([0, 1, 0])
    result = go(worker, busy=lambda: next(seen), sleep=sleep, concurrency=2)
    assert result.reflected == 2


def test_busy_run_row_drops_one_report_then_recovers(worker, cli_env):
    seed_many(worker.db, 1)
    seen = iter([1, 1, 0])
    times = []
    with db.connect(cli_env.url) as other:
        other.execute("set idle_in_transaction_session_timeout = '5s'")

        def sleep(_):
            times.append(snapshot(other)['reported_at'])
            if len(times) == 1:
                other.execute('begin')
                other.execute('select id from dream_runs for update')
            else:
                other.execute('rollback')

        result = go(worker, busy=lambda: next(seen), sleep=sleep)
    assert result.reflected == 1 and times[0] == times[1]
    p = snapshot(worker.db)['progress']
    assert p['processed'] == 1 and p['final']
