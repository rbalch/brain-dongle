from datetime import UTC, datetime, timedelta

import pytest

from brain_dongle import dream_views

NOW = datetime(2026, 5, 5, 12, tzinfo=UTC)


@pytest.fixture
def run():
    return {
        'id': 15,
        'model': 'local-model',
        'prompt_version': 'p1',
        'started_at': NOW - timedelta(minutes=5),
        'finished_at': None,
        'status': 'running',
        'reported_at': NOW,
        'interrupted': False,
        'reflected': 0,
        'corrections': 0,
        'lessons_new': 0,
        'lessons_reinforced': 0,
        'lessons_narrowed': 0,
        'lessons_replaced': 0,
        'episodes_failed': 0,
        'progress': {
            'stage': 'reflection',
            'wait': 'spark',
            'planned': 7,
            'processed': 4,
            'screen_skipped': 1,
            'in_flight': 1,
            'queued': 1,
            'unresolved': 1,
            'notes': 3,
            'failed': 2,
            'corrections': 1,
            'new': 0,
            'reinforced': 1,
            'narrowed': 0,
            'replaced': 0,
            'held': 0,
            'promoted': 0,
            'recent': [{'at': NOW.isoformat(), 'stage': 'notes', 'count': 3}],
        },
    }


def watch(run, age=0):
    return dream_views.watch(run, NOW + timedelta(seconds=age)).plain('watch')


def test_only_a_fresh_report_can_claim_contention(run):
    current = watch(run, 89)
    assert 'Waiting for the Spark' in current
    assert '4 / 7 processed' in current and '3 reflected' in current and '1 screen skips' in current
    assert '1 in flight' in current and '1 queued' in current and '1 unresolved' in current
    stale = watch(run, 91)
    assert 'Waiting' not in stale and 'No recent update' in stale and 'last known' in stale.lower()
    run['progress'].update(wait='metrics', stage='decision')
    assert 'Metrics unavailable' in watch(run) and 'Decision' in watch(run)


def test_final_counters_beat_stale_progress_and_unknown_reason_stays_unknown(run):
    run.update(finished_at=NOW, status='stopped', reflected=5)
    text = watch(run, 91)
    assert '5 processed' in text and 'Stopped' in text and 'unknown' in text
    assert 'Waiting' not in text and 'No recent' not in text and 'limit' not in text.lower()


def test_interruption_keeps_last_known_and_legacy_unknown(run):
    run.update(finished_at=NOW, status='failed', interrupted=True)
    assert '4 / 7 processed' in watch(run) and 'last known' in watch(run).lower()
    run.update(progress=None, reported_at=None)
    assert 'unknown' in watch(run) and '0 processed' not in watch(run)
    assert 'unknown' in dream_views.morning([run], None).plain('morning')
    run.update(status='ok', interrupted=False)
    assert '0 processed' in dream_views.morning([run], None).plain('morning')


def test_untrusted_values_never_supply_status_or_activity_labels(run):
    bad = '\x1b[2J\n\u202efake'
    run.update(model=bad * 500, prompt_version=bad)
    run['progress'].update(stage=bad, wait=bad, recent=[{'stage': bad, 'at': bad, 'count': bad}] * 500, planned=bad)
    text = watch(run)
    assert '\x1b' not in text and '\u202e' not in text and '\nfake' not in text
    assert len(text) < 1200 and 'fake' not in text.splitlines()[0]
