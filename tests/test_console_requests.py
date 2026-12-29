"""Exercise both screens against a disposable receiver and a real database."""

from datetime import timedelta

import pytest

from brain_dongle.console import ConsoleService
from tests.test_console import FULL, NOW, OWNER, PERSONAL
from tests.test_console_roster import AGENT, TARGET

POLICY = FULL | {'agent_write': True, 'audience': True, 'archive': True}
PROMPT = PERSONAL | {'thread': '1700000000.000001', 'message': '1700000000.000001'}
END = NOW + timedelta(hours=1)


class Receiver:
    def __init__(self):
        self.sent = []
        self.outcome = 'received'

    def deliver_connected(self, **request):
        self.sent.append(request)
        if self.outcome == 'timeout':
            raise TimeoutError
        return self.outcome


@pytest.fixture
def connected(db):
    peer = Receiver()
    service = ConsoleService(db, box=peer, now=lambda: NOW)
    key = service.register_box(target=TARGET, policy=POLICY, personal=PERSONAL, until=END)
    agent = AGENT | {'state': 'idle', 'account': 'acme', 'can_answer': True, 'can_assign': True}
    service.refresh_box(key, [agent])
    return service, {'box': key, **TARGET, **agent}


def ask(service, target, name='q1', **options):
    return service.question(target=target | {'question': name}, text='Reuse the table?', until=END, **options)


def test_thread_is_exact_and_first_answer_wins(connected, db):
    service, target = connected
    item = ask(service, target)
    key, rev = item['id'], item['revision']
    assert service.bind_prompt(key, rev, **PROMPT)
    for field in PROMPT:
        assert not service.answer(key, rev, actor=PROMPT | {field: 'other'}, text='No')
    assert not service.answer(key, rev + 1, actor=OWNER, text='No')
    assert service.answer(key, rev, actor=PROMPT, text='Yes')
    assert not service.answer(key, rev, actor=OWNER, text='Race')
    assert len(service.box.sent) == 1 and service.box.sent[0]['kind'] == 'answer'
    assert service.jobs() == []
    assert db.execute('select body from console_request').fetchone() == (None,)
    assert not ask(service, target)
    assert service.questions() == []


@pytest.mark.parametrize(
    'change',
    [
        {'company': 'north'},
        {'account': 'different'},
        {'session': 'other'},
        {'extra': 'secret'},
        {'can_assign': 1},
        {'port': 22},
    ],
)
def test_forged_target(connected, change):
    service, target = connected
    assert not service.assign(target=target | change, text='Work', actor=OWNER)
    assert not service.box.sent


def test_multiple_prompts_and_revision(connected):
    service, target = connected
    first = ask(service, target)
    second = ask(service, target, 'q2')
    assert len(service.questions()) == 2
    assert service.bind_prompt(first['id'], 1, **PROMPT)
    assert not service.bind_prompt(second['id'], 1, **PROMPT)
    replacement = ask(service, target, 'q3', replaces=first['id'])
    assert not service.answer(first['id'], 1, actor=PROMPT, text='Too late')
    assert not service.bind_prompt(replacement['id'], replacement['revision'], **PROMPT)
    assert service.answer(second['id'], 1, actor=OWNER, text='Second')
    assert service.box.sent[0]['target']['question'] == 'q2'


def test_lost_receipt_never_resends(connected):
    service, target = connected
    item = ask(service, target)
    service.box.outcome = 'timeout'
    service.answer(item['id'], 1, text='Once', actor=OWNER)
    assert not service.answer(item['id'], 1, text='Retry', actor=OWNER)
    assert service.questions()[0]['state'] == 'unknown'
    assert len(service.box.sent) == 1


@pytest.mark.parametrize('action', ['late', 'paused', 'expired', 'revoked', 'account', 'ambiguous'])
def test_recheck_before_delivery(connected, db, action):
    service, target = connected
    item = ask(service, target)
    key = target['box']
    if action == 'late':
        service.now = lambda: NOW + timedelta(minutes=2)
    if action == 'paused':
        service.control_box(key, 'pause')
    if action == 'expired':
        service.now = lambda: END
    if action == 'revoked':
        service.revoke('acme')
    if action == 'account':
        service.refresh_box(key, [target | {'account': 'new'}])
    if action == 'ambiguous':
        service.refresh_box(key, [target, target | {'pane_id': 'w1:p2'}])
    assert not service.answer(item['id'], 1, text='No', actor=OWNER)
    assert not service.box.sent
    if action in ('expired', 'revoked'):
        assert not db.execute('select * from console_request').fetchall()


def test_invalid_text_and_choices(connected):
    service, target = connected
    item = ask(service, target, choices=['Blue', 'Orange'], free_reply=False)
    for text in ('Neither', 'Blue\x1b', 'x' * 4001):
        assert not service.answer(item['id'], 1, text=text, actor=OWNER)
    assert service.answer(item['id'], 1, text='Blue', actor=OWNER)
    assert len(service.box.sent) == 1


def test_proposal_never_posts(connected):
    service, target = connected
    item = service.feedback(
        target=target | {'question': 'proposal'}, text='Check timeouts.', state='proposed', until=END
    )
    assert service.answer(item['id'], 1, text='Yes', actor=OWNER)
    assert service.box.sent[0]['kind'] == 'feedback'
    assert not service.feedback(target=target | {'question': 'posted'}, text='Posted.', state='posted', until=END)


def test_replace_same_client_request(connected):
    service, target = connected
    old = ask(service, target)
    assert service.bind_prompt(old['id'], 1, **PROMPT)
    new = ask(service, target, replaces=old['id'])
    assert new and new['revision'] == 2
    assert not service.answer(old['id'], 1, actor=PROMPT, text='Stale')
    assert service.answer(new['id'], 2, actor=OWNER, text='New')
    assert service.box.sent[0]['revision'] == 2


def test_question_and_receipt_follow_session(connected):
    service, target = connected
    item = ask(service, target)
    service.refresh_box(target['box'], [target | {'state': 'waiting', 'pane_id': 'w1:p3'}])
    assert service.questions()
    service.box.outcome = 'timeout'
    assert service.answer(item['id'], 1, actor=OWNER, text='Yes')
    moved = target | {'state': 'working', 'pane_id': 'w1:p2'}
    service.refresh_box(target['box'], [moved])
    assert service.questions()
    service.box.check_receipt = lambda **kw: 'received'
    assert service.request_receipt(item['id'])
    assert not service.questions() and len(service.box.sent) == 1


def test_changed_during_receipt(connected):
    service, target = connected
    service.box.outcome = 'timeout'
    service.assign(target=target, text='Test', actor=OWNER)
    item = service.questions()[0]

    def changed(**kw):
        service.control_box(target['box'], 'pause')
        return 'received'

    service.box.check_receipt = changed
    assert not service.request_receipt(item['id'])


def test_unverified_feedback_receipt(connected):
    service, target = connected
    assert not service.feedback(
        target=target | {'question': 'post'},
        state='posted',
        text='Posted',
        until=END,
        receipt={'provider': 'github.com', 'repo': 'acme/web', 'post': '42'},
    )


@pytest.mark.parametrize('flag', ['history', 'questions', 'agent_write'])
def test_independent_permissions(db, flag):
    service = ConsoleService(db, box=Receiver(), now=lambda: NOW)
    key = service.register_box(
        target=TARGET, policy=POLICY | {'history': True, 'questions': True, flag: False}, personal=PERSONAL, until=END
    )
    agent = AGENT | {'account': 'acme', 'can_answer': True, 'can_assign': True}
    service.refresh_box(key, [agent])
    target = {'box': key, **TARGET, **service.boxes()[0]['roster'][0]}
    assert bool(service.track(target=target, goal='Inspect')) == (flag != 'history')
    assert bool(ask(service, target)) == (flag != 'questions' and flag != 'agent_write')


def test_close_job_retires_questions(connected):
    service, target = connected
    job = service.track(target=target, goal='Check')
    item = ask(service, target, job=job)
    assert item and service.close(job, outcome='Stopped', actor=OWNER)
    assert not service.questions()
    assert not service.bind_prompt(item['id'], 1, **PROMPT)


def test_replacement_cannot_take_another_open_request(connected):
    service, target = connected
    first = ask(service, target)
    second = ask(service, target, 'q2')
    assert not ask(service, target, 'q2', replaces=first['id'])
    assert {item['id'] for item in service.questions()} == {first['id'], second['id']}
