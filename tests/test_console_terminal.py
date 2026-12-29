"""Drive the live screen with synthetic watches and a cell buffer."""

import curses as c
from datetime import timedelta
from unittest.mock import Mock

import pytest

from brain_dongle.console.terminal import Console
from tests.test_console import NOW, TARGET, THREAD


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    service = Mock()
    service.now.return_value = NOW
    watches = []
    items = []
    for i in range(21):
        target = TARGET | {'session': f'agent-{i}', 'agent': 'Claude', 'host': f'box-{i}'}
        w = {
            'id': i,
            'target': target,
            'status': 'ok',
            'state': 'active',
            'last_success': NOW,
            'interval_seconds': 60,
            'generation': 1,
            'roster': {'state': 'working' if i != 7 else 'waiting', 'task': f'Task {i}'},
        }
        watches.append(w)
        items.append(
            w
            | {
                'watch': i,
                'kind': 'agent',
                'state': 'pending',
                'watch_state': 'active',
                'revision': 1,
                'evidence': {'check': 'failed', 'task': '\x1b[31m\u202ehidden'},
                'history': [],
                'thread': THREAD,
                'expires': NOW + timedelta(hours=1),
                'draft': f'Investigate {i}.',
            }
        )
    service.watches.return_value = watches
    service.inbox.return_value = items
    service.detail.side_effect = lambda i: next((r for r in items if r['id'] == i), {})
    return Console(Mock(), service, Mock())


def draw(app, width=80, height=24):
    rows = [[' '] * width for _ in range(height)]

    def put(y, x, text, style):
        assert x >= 0 and len(text) + x <= width and 0 <= y < height and text.isprintable()
        rows[y][x : x + len(text)] = text

    app.screen.getmaxyx.return_value = (height, width)
    app.screen.addstr.side_effect = put
    app.draw()
    return '\n'.join(''.join(row) for row in rows)


def test_page_and_refresh(app):
    assert draw(app).count('Investigate') == 6
    app.key(']')
    assert '7-12 of 21' in draw(app)
    app.key('\n')
    assert 'box-6' in draw(app)
    app.key('\x1b')
    assert '7-12 of 21' in draw(app)
    app.key('c')
    assert '1-18 of 21' in draw(app)
    app.key('\n')
    app.service.inbox.return_value.pop(6)
    app.refresh()
    assert 'gone' in draw(app)
    app.key('y')
    app.service.decide.assert_not_called()


@pytest.mark.parametrize(('width', 'height'), [(48, 22), (80, 24)])
def test_tabs_and_no_match(app, width, height):
    watches = app.service.watches.return_value
    watches.append(watches[0])
    watches[0]['last_success'] = NOW - timedelta(hours=2)
    app.refresh()
    app.key('2')
    page = draw(app, width, height)
    assert '1 waiting' in page and '19 working' in page
    assert page.index('Task 7') < page.index('Task 1')
    app.key(c.KEY_HOME)
    app.key('3')
    assert 'agent-7' in draw(app, width, height)
    app.key('1')
    app.key('\n')
    assert 'box-7' in draw(app, width, height)
    assert 'Resize' in draw(app, 30, 12)


def test_complete_review_before_approval(app):
    app.service.inbox.return_value[0]['draft'] = 'x' * 3000
    app.key('\n')
    draw(app)
    app.key(c.KEY_END)
    draw(app)
    app.key('y')
    app.service.decide.assert_not_called()
    app.key(c.KEY_HOME)
    for _ in range(10):
        draw(app)
        app.key(']')
    assert 'Approve' in draw(app)
    app.key('\t')
    app.key('\n')
    app.service.decide.assert_called_once_with(0, 1, 'approve', actor={'terminal': 'owner'})


def test_editor_and_stale_revision(app):
    app.key('\n')
    draw(app)
    app.key('e')
    app.key(c.KEY_HOME)
    for key in ('[', ']', c.KEY_LEFT, 'q'):
        app.key(key)
    assert '[q▏]' in draw(app, 48, 22)
    app.service.inbox.return_value[0]['revision'] = 2
    app.refresh()
    app.key('\n')
    app.service.decide.assert_not_called()


def test_revoke_before_ssh(app, monkeypatch):
    monkeypatch.setattr(c, 'endwin', lambda: None)
    app.key('2')
    app.key('\n')
    draw(app)
    app.key('\t')
    app.service.watches.return_value.pop(0)
    app.key('\n')
    app.service.box.terminal.assert_not_called()


def test_draft_limit_is_visible_and_blocks_truncated_save(app):
    app.service.inbox.return_value[0]['draft'] = 'a' * 4000
    app.key('\n')
    draw(app)
    app.key('e')
    app.key('x')
    assert 'limit' in draw(app)
    app.key('\n')
    app.service.decide.assert_not_called()


def test_no_demo_actions(app):
    app.key('\n')
    draw(app)
    for key in '0sy':
        app.key(key)
    app.service.decide.assert_not_called()


def test_same_session_id_different_clients(app):
    watches = app.service.watches.return_value
    first = watches[0]
    watches.append(first | {'id': 60, 'target': first['target'] | {'agent': 'Codex'}})
    app.refresh()
    assert len(app.agents) == 22
