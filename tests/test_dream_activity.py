"""Use only synthetic episodes in the disposable schema."""

import time
from datetime import UTC, datetime
from unittest.mock import Mock
from uuid import uuid4

import pytest

from brain_dongle import dream_activity, lessons, recap
from brain_dongle.db import connect
from tests.conftest import schema_url
from tests.episode_fixtures import new_version
from tests.test_lessons import mk_lesson, seed_evidence
from tests.test_recap import event, mk_run
from tests.test_reflect import MODEL, seed


def read(db, *, plain=False):
    with db.transaction():
        db.execute('set transaction read only, isolation level repeatable read')
        return dream_activity.read(db, plain=plain)


def test_hold_is_explicit_but_never_goes_into_recap(db):
    run = mk_run(db)
    lesson = mk_lesson(db, 'Hold this rule.', status='candidate')
    outcome = lessons.promote_judged(db, Mock(), lesson, model=MODEL)
    assert outcome.startswith('held:')
    assert 'Held' in read(db).plain('activity')
    assert recap.lines(db, MODEL, datetime.now(UTC)) == ([run], [])
    event(db, mk_lesson(db, 'Different rule.'), 'new')
    lines = recap.lines(db, MODEL, datetime.now(UTC))[1]
    assert 'Different rule.' in ' '.join(lines)
    assert 'Hold this rule.' not in ' '.join(lines)


def test_hold_write_failure_preserves_verdict_and_result(fresh_db):
    db = fresh_db
    lesson = mk_lesson(db, 'Test this rule.', status='candidate')
    (episode,) = seed(db, ['test this rule'], sid=str(uuid4()))
    seed_evidence(db, lesson, [(episode, 'support')])
    db.execute("alter table lesson_events add constraint no_holds check(action <> 'hold')")
    chat = Mock()
    chat.complete_json.return_value = {'shows': False, 'says_everywhere': False, 'why': 'unrelated'}
    assert lessons.promote_judged(db, chat, lesson, model=MODEL).startswith('held:')
    assert lessons.sightings(db, lesson).rejected == 1
    assert db.execute('select action from lesson_events').fetchall() == []


@pytest.fixture
def sample(db):
    mk_run(db)
    a, b = seed(
        db, ['synthetic ask', 'synthetic reply'], ['synthetic answer', 'ok'], sid=str(uuid4()), cwd='/demo/orbit'
    )
    db.execute('update sessions set git_branch=%s', ('test/branch\033[2J',))
    lesson = mk_lesson(db, 'Use fixtures.\033[2J\u202e', scope=('repo', 'orbit'), status='candidate')
    seed_evidence(db, lesson, [(a, 'support'), (b, 'support')])
    db.execute(
        "update lesson_evidence set verdict='rejected',why='synthetic verdict',judged_at=now() where episode_id=%s",
        (b,),
    )
    db.execute(
        "insert into lesson_events (lesson_id,action,episode_id,detail) values (%s,'new',%s,'synthetic reason')",
        (lesson, a),
    )
    return lesson, a, b


def test_evidence_is_private_and_rejected_examples_never_add_support(db, sample):
    lesson, a, b = sample
    frame = read(db, plain=True)
    plain = frame.plain('activity')
    for text in (
        'Since',
        'New',
        f'#{lesson}',
        'Use fixtures.',
        'candidate',
        'repo orbit',
        '1 supporting',
        '1 rejected',
    ):
        assert text in plain
    assert not frame.rows[0].details
    for text in ('synthetic', 'Held', 'hostA', '/demo', 'branch', '\033', '\u202e'):
        assert text not in plain
    details = '\n'.join(read(db).rows[0].details)
    for text in (
        f'Event episode #{a}',
        f'Episode #{b}',
        'claude',
        'hostA',
        'test/branch',
        '/demo/orbit',
        '1 session',
        '1 day',
        'Rejected',
        'Judge',
        'synthetic verdict',
        'synthetic ask',
        'synthetic answer',
        'Human reply',
        'synthetic reply',
        'synthetic reason',
    ):
        assert text in details
    assert '\033' not in details and '\u202e' not in details


def test_no_latest_run_and_no_changes(db):
    assert 'No runs yet' in read(db).plain('activity')
    event(db, mk_lesson(db, 'Old lesson'), 'new')
    mk_run(db, started_h=0)
    assert not read(db).rows


def test_five_newest_by_time_and_id_include_manual_edits(db, sample):
    lesson, *_ = sample
    for action in ('new', 'reinforce', 'narrow', 'replace', 'promote', 'edit'):
        event(db, lesson, action)
    db.execute('update lesson_events set at=now()')
    frame = read(db)
    assert [r.id for r in frame.rows] == [7, 6, 5, 4, 3]
    assert 'Manual' in frame.rows[0].lines[0]
    promoted = '\n'.join(frame.rows[1].details)
    assert 'No linked episode' in promoted and 'Lesson evidence' in promoted and 'synthetic ask' in promoted
    assert 'Event episode #' not in promoted


@pytest.mark.parametrize(
    'change',
    [
        "update lessons set scope_value = 'other'",
        "update lessons set scope_value = '/elsewhere/orbit'",
        'update lessons set scope_value = null',
        "update lessons set scope_type='global',scope_value=null,kind='fact'",
        "update lessons set scope_type='language',scope_value='python'",
        "update sessions set cwd='/client/orbit'",
        'update episodes set project=null',
        "update episodes set project='/another/orbit'",
        'update lesson_events set episode_id=null',
        'delete from lesson_evidence where episode_id=1',
        "update lesson_evidence set stance='contradict' where episode_id=1",
        "update turns set source='pi'",
        'update episodes set prev_episode_id=null where seq=2',
        "update sessions set host='different'",
    ],
)
def test_missing_or_conflicting_source_hides_private_fields(db, sample, change):
    db.execute(change)
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details
    assert '/elsewhere' not in read(db, plain=True).plain('activity')
    for text in ('synthetic', 'hostA', '/demo', 'test/branch', '/client'):
        assert text not in details


def test_same_repo_name_in_other_client_cannot_supply_evidence(db, sample):
    lesson, *_ = sample
    (other,) = seed(db, ['synthetic conflict'], sid=str(uuid4()), cwd='/other/orbit')
    seed_evidence(db, lesson, [(other, 'support')])
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details
    assert 'synthetic' not in details and '/other' not in details


@pytest.mark.parametrize(
    'change',
    [
        "update turns set text='forged' where seq=0",
        "update turns set text='forged' where seq=2",
        "update turns set text='forged' where seq=1",
        "update lesson_events set action='hold'",
        "update lessons set scope_type='org',scope_value='/wrong/demo'",
    ],
)
def test_an_inconsistent_exchange_cannot_supply_source_text(db, sample, change):
    db.execute(change)
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details
    assert 'synthetic' not in details


def test_window_keeps_event_and_rejections_and_checks_older_sources(db, sample):
    lesson, a, b = sample
    more = seed(db, [f'line {i}' for i in range(65)], sid=str(uuid4()), cwd='/demo/orbit')
    seed_evidence(db, lesson, [(ep, 'support') for ep in more])
    details = '\n'.join(read(db).rows[0].details)
    assert f'Episode #{a} ' in details and f'Episode #{b} ' in details and 'synthetic verdict' in details
    assert details.count('Episode #') == 50 and '50 of 67' in details
    db.execute("update episodes set project='/other/orbit' where id=%s", (more[0],))
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details and 'synthetic' not in details


def test_locked_event_table_does_not_delay_hold(db, test_schema):
    lesson = mk_lesson(db, 'Hold this rule.', status='candidate')
    with connect(schema_url(test_schema)) as other, other.transaction():
        other.execute('lock table lesson_events in access exclusive mode')
        db.execute("set statement_timeout='3s'")

        start = time.monotonic()
        assert lessons.promote_judged(db, Mock(), lesson, model=MODEL).startswith('held:')
        assert time.monotonic() - start < 2


@pytest.mark.parametrize(('scope', 'value'), [('global', None), ('repo', '/demo/orbit'), ('org', 'demo')])
def test_known_boundaries_show_the_exchange(db, sample, scope, value):
    db.execute('update lessons set scope_type=%s,scope_value=%s', (scope, value))
    assert 'synthetic ask' in '\n'.join(read(db).rows[0].details)


@pytest.mark.parametrize('turn', [0, 1, 2], ids=['ask', 'answer', 'reply'])
@pytest.mark.parametrize('conflict', ['path', 'client'])
def test_turn_must_match_session_transcript_and_client(db, sample, turn, conflict):
    # Only the first episode is evidence. The next turn must pass its own check.
    db.execute('delete from lesson_evidence where episode_id=%s', (sample[2],))
    db.execute("""update sessions set meta='{"client_id":"alpha"}'""")
    db.execute("""update turns set raw='{"client_id":"alpha"}'""")
    if conflict == 'path':
        db.execute('update turns set file_version_id=%s where seq=%s', (new_version(db, 'elsewhere'), turn))
    else:
        db.execute("""update turns set raw='{"client_id":"beta"}' where seq=%s""", (turn,))
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details
    for private in ('synthetic', 'hostA', '/demo', 'test/branch'):
        assert private not in details


def test_turns_from_an_earlier_version_of_the_same_transcript_are_valid(db, sample):
    version = new_version(db, 'updated')
    db.execute(
        'update file_versions set rel_path=(select rel_path from file_versions where id<>%s) where id=%s',
        (version, version),
    )
    db.execute("""update sessions set meta='{"client_id":"alpha"}', file_version_id=%s""", (version,))
    db.execute("""update turns set raw='{"client_id":"alpha"}'""")
    details = '\n'.join(read(db).rows[0].details)
    for text in ('synthetic ask', 'synthetic answer', 'synthetic reply'):
        assert text in details


@pytest.mark.parametrize('claim', ['{"project":"/elsewhere"}', '{"source":"pi"}', '{"client":"pi"}', '[]'])
def test_session_metadata_cannot_contradict_source_or_folder(db, sample, claim):
    db.execute('update sessions set meta=%s::jsonb', (claim,))
    details = '\n'.join(read(db).rows[0].details)
    assert 'Source unavailable' in details and 'synthetic' not in details
