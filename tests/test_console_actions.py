"""Connected sessions in the owner terminal. All client reads use a fake box."""

import curses as c
from datetime import timedelta
from unittest.mock import Mock
from uuid import uuid4

import pytest

from brain_dongle.console import ConsoleService
from brain_dongle.console.terminal import Console
from tests.test_console import NOW, OWNER
from tests.test_console_connected import Connected
from tests.test_console_roster import POLICY, TARGET
from tests.test_console_terminal import draw


@pytest.fixture
def app(db, monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    service = ConsoleService(db, box=Connected(), now=lambda: NOW)
    key = service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
    service.enable_clients(key, actor=OWNER, history=True, questions=True, updates=True)
    service.read_box(key)
    result = Console(Mock(), service, Mock())
    result.key('p')
    return result


def choose(app, action):
    draw(app)
    assert action in app.actions
    app.key('\t')
    for _ in range(app.actions.index(action)):
        app.key(c.KEY_RIGHT)
    app.key('\n')


def type_text(app, text):
    for key in text:
        app.key(key)
    app.key('\n')


def test_assignment_needs_review_and_receipt(app):
    app.key('\n')
    choose(app, 'give work')
    type_text(app, 'Check retries')
    assert not app.service.box.sent
    review = draw(app)
    for text in ('Billing', 'Check retries', 'acme-dev', 'Claude', '/demo/app'):
        assert text in review
    choose(app, 'send')
    assert app.service.box.sent[0]['text'] == 'Check retries'
    assert 'received' in draw(app)


@pytest.mark.parametrize('change', ['connection', 'stale', 'interrupted'])
def test_assignment_cannot_follow_a_replacement(app, change):
    app.key('\n')
    choose(app, 'give work')
    type_text(app, 'Check retries')
    draw(app)
    app.key('\t')
    if change == 'connection':
        app.service.box.client['connection'] = str(uuid4())
        app.service.read_box(1)
    elif change == 'stale':
        app.service.now = lambda: NOW + timedelta(minutes=5)
    else:
        app.service._claim_read(1, False)
    app.key('\n')
    assert not app.service.box.sent


def prompt(app, kind='answer', text='Reuse the table?', free=False):
    app.service.box.client.update(
        state='waiting',
        prompt={
            'question': str(uuid4()),
            'text': text,
            'kind': kind,
            'revision': 1,
            'deadline': NOW.timestamp() + 180,
            'choices': [] if kind == 'feedback' else ['Yes', 'No'],
            'free_reply': free or kind == 'feedback',
        },
    )
    app.service.read_box(1)
    app.refresh()
    app.key('1')
    app.key('\n')


def test_question_choices_no_implicit_grant(app):
    prompt(app)
    view = draw(app)
    assert 'Reuse the table?' in view and 'Yes' in view
    assert 'reply' not in app.actions
    choose(app, 'choice 1')
    assert app.service.box.sent[0]['kind'] == 'answer'
    assert app.service.box.sent[0]['text'] == 'Yes'
    assert not app.service.questions()


def test_proposal_only_sends_changes(app):
    prompt(app, 'feedback', 'Ask for tests')
    assert 'Nothing posted' in draw(app)
    choose(app, 'suggest changes')
    type_text(app, 'Cover duplicates.')
    assert app.service.box.sent[0]['text'] == 'Cover duplicates.'
    assert app.service.box.sent[0]['kind'] == 'feedback'


def test_long_prompt_blocks_reply_until_seen(app):
    prompt(app, text='a' * 3600 + 'tail', free=True)
    draw(app, 48, 22)
    app.key(c.KEY_END)
    draw(app, 48, 22)
    assert not app.actions
    app.key(c.KEY_HOME)
    for _ in range(8):
        draw(app, 48, 22)
        app.key(']')
    assert 'tail' in draw(app, 48, 22)
    assert 'reply' in app.actions


def test_track_and_close_with_an_outcome(app):
    app.key('\n')
    choose(app, 'track job')
    type_text(app, 'Investigate retries')
    app.key('j')
    assert 'Investigate retries' in draw(app)
    app.key('\n')
    choose(app, 'close job')
    type_text(app, 'Tested')
    assert app.service.jobs()[0]['state'] == 'closed'


def test_changed_question_cannot_receive_typed_reply(app):
    prompt(app, free=True)
    choose(app, 'reply')
    app.service.box.client['prompt']['text'] = 'New question'
    app.service.read_box(1)
    type_text(app, 'Yes')
    assert not app.service.box.sent
    assert 'changed' in draw(app)


def test_check_receipt_does_not_send_twice(app, monkeypatch):
    sent = Mock(return_value='unknown')
    monkeypatch.setattr(app.service.box, 'deliver_connected', sent)
    monkeypatch.setattr(app.service.box, 'check_receipt', lambda **kw: 'received', raising=False)
    prompt(app)
    choose(app, 'choice 2')
    assert 'Outcome unknown' in draw(app)
    app.key('\n')
    choose(app, 'receipt')
    assert 'received' in draw(app)
    sent.assert_called_once()


def test_handoff_only_lists_live_same_company_and_reviews_edited_text(app):
    service = app.service
    for n, company in enumerate(['acme', 'north'], 2):
        target = TARGET | {
            'company': company,
            'host': f'dev{n}',
            'alias': f'dev{n}',
            'host_id': 'ssh-ed25519 ' + chr(65 + n) * 68,
        }
        key = service.register_box(target=target, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
        service.enable_clients(key, actor=OWNER, history=True, questions=True, updates=True)
        service.box.client.update(session=str(uuid4()), connection=str(uuid4()))
        service.read_box(key)
    app.key('\n')
    choose(app, 'track job')
    type_text(app, 'Review retries')
    app.key('j')
    app.key('\n')
    assert 'dev2' in draw(app) and 'dev3' not in draw(app)
    choose(app, 'hand off 1')
    type_text(app, ' Test twice.')
    assert not service.box.sent and 'Test twice.' in draw(app)
    choose(app, 'send')
    assert service.box.sent[0]['text'].endswith(' Test twice.')
    assert service.jobs()[0]['owner']['alias'] == 'dev2'


@pytest.mark.parametrize('undo', [True, False])
def test_connect_from_active_box(app, monkeypatch, undo):
    if not undo:
        app.service.control_box(1, 'cancel')
        key = app.service.register_box(target=TARGET, policy=POLICY, personal={}, until=NOW + timedelta(hours=1))
        app.service.read_box(key)
        app.refresh()
    monkeypatch.setattr(c, 'endwin', lambda: None)
    monkeypatch.setattr('builtins.input', lambda question: '')
    connect = Mock(return_value=0)
    monkeypatch.setattr('brain_dongle.commands.console.connect_clients', connect)
    app.key('3')
    app.key('\n')
    current = app.current['id']
    choose(app, 'disconnect' if undo else 'connect')
    assert connect.call_args.args[1].id == current
    assert connect.call_args.args[1].undo is undo


def test_track_from_jobs_after_entering_goal(app):
    app.key('j')
    app.key('n')
    type_text(app, 'Look for regressions')
    assert 'Claude' in draw(app) and 'Look for regressions' in draw(app)
    assert not app.service.jobs()
    choose(app, 'track 1')
    assert app.service.jobs()[0]['goal'] == 'Look for regressions'
    assert not app.service.box.sent


def test_interrupted_read_invalidates_job_target_list(app):
    app.key('j')
    app.key('n')
    type_text(app, 'Look for regressions')
    draw(app)
    app.key('\t')
    app.service._claim_read(1, False)
    app.key('\n')
    assert not app.service.jobs()
    assert 'Claude' not in draw(app)


@pytest.mark.parametrize('editor', ['give work', 'reply', 'new job'])
def test_editor_survives_scheduled_read_without_replaying_enter(app, editor):
    if editor == 'new job':
        app.key('j')
        app.key('n')
    else:
        if editor == 'reply':
            prompt(app, free=True)
        else:
            app.key('\n')
        choose(app, editor)
    app.key('X')
    app.service.now = lambda: NOW + timedelta(seconds=61)
    app.refresh()  # overdue, before a worker starts
    app.service._claim_read(1, True)
    app.refresh()
    app.key('Y')
    app.key('\n')
    assert app.editing == editor and app.text == 'XY'
    assert 'refresh' in draw(app).lower()
    app.service.box.client.update(update='Still here')
    app.service.read_box(1)
    app.key('\n')  # The screen still shows a refresh warning.
    app.refresh()
    assert app.editing == editor and app.text == 'XY'
    assert not app.service.box.sent
    type_text(app, 'Z')
    if editor == 'give work':
        choose(app, 'send')
    elif editor == 'new job':
        choose(app, 'track 1')
        assert app.service.jobs()[0]['goal'] == 'XYZ'
        return
    assert app.service.box.sent[0]['text'] == 'XYZ'


@pytest.mark.parametrize('replacement', [True, False])
def test_refresh_during_goal_review_requires_new_confirmation(app, replacement):
    app.key('\n')
    choose(app, 'give work')
    type_text(app, 'Check retries')
    draw(app)
    app.key('\t')
    app.service._claim_read(1, False)
    app.key('\n')
    assert 'Claude' not in draw(app) and not app.actions
    if replacement:
        app.service.box.client.update(connection=str(uuid4()))
    app.service.read_box(1)
    app.refresh()
    assert not app.service.box.sent
    if replacement:
        assert not app.opened
    else:
        assert 'Check retries' in draw(app)
        app.key('\n')
        assert not app.service.box.sent
        choose(app, 'send')
        assert app.service.box.sent[0]['text'] == 'Check retries'


@pytest.mark.parametrize('menu', ['start work', 'planner settings', 'private slack', 'pr feedback'])
def test_connected_box_choices(app, menu):
    app.key('3')
    app.key('\n')
    draw(app)
    assert menu in app.actions
