"""Check the offline console prototype with a terminal cell buffer."""

import curses
import runpy
from unittest.mock import Mock

import pytest


@pytest.fixture
def console(monkeypatch):
    monkeypatch.setattr(curses, 'has_colors', lambda: False)
    return runpy.run_path('scripts/console_demo.py')['Console'](Mock())


def frame(console, width=80, height=24):
    canvas = [[' '] * width for _ in range(height)]

    def write(y, x, text, style):
        assert 0 <= y < height and 0 <= x and x + len(text) <= width
        canvas[y][x : x + len(text)] = text

    console.screen.addstr.reset_mock()
    console.screen.getmaxyx.return_value = height, width
    console.screen.addstr.side_effect = write
    console.draw()
    return '\n'.join(''.join(row) for row in canvas)


@pytest.mark.parametrize('width,height', [(48, 22), (80, 24), (130, 36)])
def test_console_tabs_and_target(console, width, height):
    for key, label in enumerate(('Inbox', 'Agents', 'Boxes'), 1):
        console.key(str(key))
        view = frame(console, width, height)
        for tab in ('1 Inbox', '2 Agents', '3 Boxes'):
            assert tab in view
        assert any(
            call.args[0] == 1 and label in call.args[2] and call.args[3] & curses.A_REVERSE
            for call in console.screen.addstr.call_args_list
        )
        assert '3 Repos' not in view and '4 Boxes' not in view
        if key != 2:
            assert 'Acme' in view and 'North' in view and 'Grove' in view
        assert 'Help' in view and 'Quit' in view
    console.key('1')
    console.key(curses.KEY_DOWN)
    console.key('\n')
    assert 'north-dev' in frame(console)
    assert 'acme-dev' not in frame(console)


def test_one_shared_decision(console):
    frame(console)
    console.key('\n')
    console.key('s')
    assert 'Personal Slack' in frame(console)
    console.key('e')
    for key in ' Check the migration.':
        console.key(key)
    console.key('\n')
    console.key('s')
    view = frame(console)
    assert 'Check the migration.' in view and 'v2' in view
    console.key('y')
    console.key('y')
    assert 'Working' in frame(console)
    console.key('s')
    assert 'Working' in frame(console) and 'Approve' not in frame(console)


def test_offline_and_resize(console):
    frame(console)
    console.key(curses.KEY_DOWN)
    console.key(curses.KEY_DOWN)
    console.key('\n')
    console.key('y')
    assert 'Offline' in frame(console) and 'Approve' not in frame(console)
    assert 'Resize' in frame(console, 36, 15)
    assert 'Offline' in frame(console, 48, 22)


def test_wide_text_and_long_review(console):
    frame(console, 48, 22)
    console.key('a')
    for k in '漢' * 45 + 'x':
        console.key(k)
    console.key('\n')
    assert frame(console, 48, 22).count('漢') == 45
    console.key('a')
    for k in '漢' * 180:
        console.key(k)
    draft = frame(console, 48, 22)
    assert 'Save draft' in draft and 'Scroll' not in draft
    console.key('\n')
    assert 'Scroll to review' in frame(console, 48, 22)
    console.key('y')
    assert 'Working' not in frame(console, 48, 22)
    for _ in range(20):
        console.key(curses.KEY_DOWN)
    assert 'Approve' in frame(console, 48, 22)


def test_alert_only_and_held_requests(console):
    frame(console)
    console.key(curses.KEY_DOWN)
    assert 'a Ask' not in frame(console)
    console.key('s')
    console.key('y')
    alert = frame(console)
    assert 'alerts only' in alert and 'North' not in alert and 'Approve' not in alert
    console.key('\x1b')
    console.key('\n')
    assert 'Approve' in frame(console)
    console.key('l')
    assert 'Review again' in frame(console)
    console.key('r')
    console.key('d')
    assert 'Denied' in frame(console)
    console.key('s')
    assert 'needs your attention' not in frame(console)


@pytest.mark.parametrize('width', [48, 80, 130])
def test_phone_preview_explains_scope_and_return(console, width):
    assert 's Phone preview' in frame(console, width, 22)
    console.key('s')
    view = frame(console, width, 22)
    for text in ('Personal Slack', 'PREVIEW', 'Nothing sends', 'Brain Dongle', 'Esc Console'):
        assert text in view
    assert '1 Inbox' not in view and 'Approve' in view
    console.key('e')
    console.key('!')
    console.key('\n')
    assert 'v2' in frame(console, width, 22)
    console.key('\x1b')
    assert '1 Inbox' in frame(console, width, 22) and 'v2' in frame(console, width, 22)


def test_arrows_navigate_tabs_and_actions(console):
    frame(console)
    console.key(curses.KEY_RIGHT)
    assert 'AGENTS' in frame(console)
    console.key(curses.KEY_LEFT)
    assert 'INBOX' in frame(console)
    console.key('\n')
    frame(console)
    console.key('\t')
    console.key(curses.KEY_RIGHT)
    assert 'Enter Choose' in frame(console)
    console.key('\n')
    assert 'Edit draft' in frame(console)
    console.key('\x1b')
    console.key('\t')
    console.key(curses.KEY_LEFT)
    console.key('\n')
    assert 'Review again' in frame(console)
    assert 'Working' not in frame(console)


def test_arrow_editing_and_cancel(console):
    frame(console)
    console.key('a')
    for k in [
        'a',
        'c',
        curses.KEY_LEFT,
        'b',
        curses.KEY_HOME,
        curses.KEY_DC,
        curses.KEY_END,
        curses.KEY_BACKSPACE,
        'd',
    ]:
        console.key(k)
    console.key('\n')
    assert console.item.task == 'bd'
    console.key('e')
    console.key(curses.KEY_LEFT)
    console.key('x')
    console.key('\x1b')
    assert console.item.task == 'bd'


def test_up_down_in_wrapped_editor(console):
    frame(console, 48, 22)
    console.key('a')
    for k in 'a' * 42:
        console.key(k)
    console.key(curses.KEY_UP)
    console.key('b')
    console.key(curses.KEY_DOWN)
    console.key('c')
    console.key('\n')
    assert console.item.task == 'aaaaba' + 'a' * 37 + 'c'


@pytest.mark.parametrize(
    ('suffix', 'expected'),
    [
        ('[A', curses.KEY_UP),
        ('OB', curses.KEY_DOWN),
        ('[C', curses.KEY_RIGHT),
        ('[D', curses.KEY_LEFT),
        ('[3~', curses.KEY_DC),
        ('[5~', curses.KEY_PPAGE),
        ('[6~', curses.KEY_NPAGE),
    ],
)
def test_raw_arrow_keys(console, suffix, expected):
    screen = console.screen
    screen.get_wch.side_effect = ['\x1b', *suffix]
    assert runpy.run_path('scripts/console_demo.py')['read_key'](screen) == expected


def test_visible_service_badges_and_icon_toggle(console):
    view = frame(console)
    for name in ('Claude', 'Slack', 'Codex'):
        assert name in view.split('╰')[0]
    assert 'To ' in view and 'Upgrade test failed' in view
    console.key('i')
    assert not any(ch in frame(console) for ch in '\uec81\uec82\uf198')
    console.key(curses.KEY_DOWN)
    console.key('\n')
    assert 'To Slack' in frame(console) and '#release' in frame(console)
    console.key('\x1b')
    console.key(curses.KEY_DOWN)
    console.key(curses.KEY_DOWN)
    assert 'To Codex' in frame(console)
    console.key('s')
    phone = frame(console)
    assert 'Personal Slack' in phone and 'To Codex' in phone and 'Claude' not in phone


@pytest.mark.parametrize('size', [8, 256, 1 << 24])
def test_receiver_colors(console, monkeypatch, size):
    pairs = {}
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setattr(curses, 'has_colors', lambda: True)
    monkeypatch.setattr(curses, 'COLORS', size, raising=False)
    monkeypatch.setattr(curses, 'COLOR_PAIRS', 64, raising=False)
    monkeypatch.setattr(curses, 'init_pair', lambda index, fg, bg: pairs.update({index: fg}))
    monkeypatch.setattr(curses, 'color_pair', lambda index: index)
    app = type(console)(Mock())
    styles = set()
    for _ in range(4):
        app.key('\n')
        frame(app)
        app.key('\x1b')
        styles.update(call.args[3] for call in app.screen.addstr.call_args_list if call.args[2].startswith(' To '))
        app.key(curses.KEY_DOWN)
    assert len(styles) == 3
    assert len({pairs[style & 255] for style in styles}) == 3


@pytest.mark.parametrize('width,height', [(48, 22), (80, 24), (130, 36)])
def test_agents_and_box_inventory(console, width, height):
    console.key('2')
    view = frame(console, width, height)
    top = view.split('╰')[0]
    assert 'Claude 8a71' in top and 'Codex c129' in top
    if width >= 80:
        assert 'north-dev' in top and 'vale-dev' in top and 'grove-dev' not in top
    assert 'Claude c307' not in top
    assert 'Acme/payments' in view and 'fix/upgrade' in view and '#42' in view
    assert 'Working' in top and 'Waiting' in top and '5 idle' in top
    assert 'Approve' not in view and 'To Slack' not in view
    for _ in range(5):
        console.key(curses.KEY_DOWN)
    console.key('\n')
    detail = frame(console, width, height)
    assert 'Review retry logic' in detail and 'Codex c129' in detail
    console.key('3')
    boxes = frame(console, width, height)
    assert 'acme-dev' in boxes and '3 agents' in boxes and '1 working' in boxes
    assert 'Claude 8a71' in boxes and 'Codex c129' in boxes and 'Working' in boxes
    assert 'Investigate the failing' not in boxes and 'Approve' not in boxes
    for key in ('y', 'd', 'e', 's', '\t'):
        console.key(key)
    assert frame(console, width, height) == boxes
    console.key('1')
    assert 'Review' in frame(console)


def test_box_counts_follow_work_and_mark_stale_hosts(console):
    frame(console)
    console.key('\n')
    frame(console)
    console.key('y')
    console.key('3')
    assert '2 working' in frame(console)
    console.key(curses.KEY_DOWN)
    assert 'north-dev' in frame(console) and 'Codex c129' not in frame(console)
    console.key(curses.KEY_DOWN)
    offline = frame(console)
    assert 'Last seen' in offline and 'Unknown' in offline
    assert '0 working' not in offline
    console.key('2')
    assert 'grove-dev' in frame(console) and 'offline' in frame(console)
    console.key('1')
    assert 'Grove' in frame(console) and 'Approve' not in frame(console)


def test_selected_agent_follows_box_without_duplicating_inbox(console):
    console.key('2')
    frame(console)
    console.key(curses.KEY_DOWN)
    assert 'North/payments' in frame(console).split('╰')[1]
    console.key(curses.KEY_RIGHT)
    assert 'north-dev' in frame(console).split('╰')[1]
    console.key(curses.KEY_LEFT)
    assert 'North/payments' in frame(console).split('╰')[1]
    for key in ('y', 'd', 'e', 's', '\t'):
        console.key(key)
    console.key('1')
    console.key('\n')
    assert 'To ' in frame(console) and 'Approve' in frame(console)


@pytest.mark.parametrize('page', ['1', '2', '3'])
@pytest.mark.parametrize('width,height', [(48, 22), (80, 24), (130, 36)])
def test_busy_lists_stay_inside_terminal(console, page, width, height):
    from dataclasses import replace

    console.items.extend(replace(console.items[3], host=f'node-{n}', company=f'Org{n}') for n in range(24))
    console.key(page)
    for _ in range(30):
        view = frame(console, width, height)
        assert 'Help' in view.splitlines()[-1] and 'Quit' in view.splitlines()[-1]
        assert '▸' in view
        console.key(curses.KEY_DOWN)


def test_dense_list_and_pinned_counts(console):
    console.key('2')
    view = frame(console)
    assert 'Task' in view and 'Upgrade test failed' in view and '20' in view
    assert 'waiting' in view and 'working' in view
    assert view.index('Waiting') < view.index('Working')
    console.key(curses.KEY_END)
    last = frame(console)
    assert 'Idle' in last and 'working' in last and 'waiting' in last
    assert '20/20' in last
    console.key('\n')
    detail = frame(console)
    assert 'Checks' in detail and 'working' in detail and 'waiting' in detail
    console.key('\x1b')
    assert last == frame(console)
    console.key(curses.KEY_HOME)
    assert frame(console) == view


def test_inbox_previews_page_and_preserve_selection(console):
    initial = frame(console)
    assert '1-6 of 21' in initial and 'Review' in initial
    assert 'Upgrade test failed' in initial and 'Investigate' in initial
    assert 'Approve' not in initial and 'Enter Open' in initial
    console.key('y')
    assert frame(console) == initial
    console.key(curses.KEY_NPAGE)
    page = frame(console)
    assert '7-12 of 21' in page
    selected = console.item
    console.key('\n')
    assert selected.task[:20] in frame(console)
    console.key('\x1b')
    assert frame(console) == page
    console.key('c')
    compact = frame(console)
    assert 'Expanded' in compact and console.item is selected
    console.key(curses.KEY_END)
    assert 'of 21' in frame(console)
    console.key(curses.KEY_HOME)
    console.key('c')
    assert frame(console) == initial


def test_each_agent_opens_its_own_request(console):
    console.key('2')
    for _, _, agent in console.live_agents():
        console.key('1')
        console.key('\n')
        assert agent.name in frame(console)
        console.key('2')
        console.key(curses.KEY_DOWN)


def test_follow_up_drops_waiting_label_after_approval(console):
    for _ in range(5):
        console.key(curses.KEY_DOWN)
    console.key('\n')
    assert 'Pick export fields' in frame(console)
    console.key('y')
    detail = frame(console)
    assert 'Working' in detail and 'is waiting' not in detail


@pytest.mark.parametrize('tab', ['1', '2', '3'])
def test_brackets_page_lists(console, tab):
    console.key(tab)
    first = frame(console, 48, 22)
    console.key(']')
    second = frame(console, 48, 22)
    assert second != first
    console.key('[')
    assert frame(console, 48, 22) == first
    assert '[ ] Page' in first
    console.key(curses.KEY_NPAGE)
    assert frame(console, 48, 22) == second


def test_brackets_in_draft(console):
    frame(console)
    console.key('a')
    console.key('[')
    console.key(']')
    assert console.edit == '[]'


@pytest.fixture(params=[(48, 22), (80, 24)])
def projects(console, request):
    def visit(*keys):
        for key in keys:
            console.key(key)
        return frame(console, *request.param)

    visit('p')
    return visit


def test_project_list(projects):
    assert 'p Projects' in projects('p')
    view = projects('p')
    for text in ('4 projects', '2 need you', 'Payments', 'Web', 'Reports', 'Docs', 'North', 'acme-new'):
        assert text in view


def test_project_feedback_needs_a_separate_post_decision(projects):
    detail = projects('\n')
    assert 'Proposed feedback' in detail and 'Nothing posted' in detail
    assert 'Claude 8a71' in detail and 'Suggest changes' in detail
    assert 'Personal Slack' in projects('s')
    revision = projects('e', *'Cover duplicate charges.', '\n')
    assert 'v2' in revision and 'Cover duplicate charges.' in revision
    assert 'Nothing posted' in revision
    pending = projects('y', 's', 'y')
    assert 'Approve post' in pending and 'Acme/payments #42' in pending
    assert 'Cover duplicate charges.' in pending and 'Nothing posted' in pending
    posted = projects('a')
    assert 'Feedback posted' in posted and 'Follow up' in posted
    assert 'Approve post' not in projects('s', 'a')
    assert 'Follow-up received' in projects('f', *'Check again.', '\n')


def test_give_work_and_answer_once_in_slack(projects):
    assert 'Give work' in projects('\n')
    draft = projects('g', *'Check retries.', '\n')
    assert 'Codex c129' in draft and 'Check retries.' in draft and 'Send' in draft
    assert 'Reuse the payments table?' in projects('y', 's')
    pending = projects('v')
    assert 'Waiting' in pending and 'Idle' not in pending
    receipt = projects('v', 'r', *'Use it.', '\n')
    assert 'received' in receipt and 'Working' in receipt
    assert 'Codex c129' in receipt and 'Reply' not in receipt
    assert 'Working' in projects('s', 'r')
    feedback = projects('v')
    assert 'Proposed feedback' in feedback and 'Working' in feedback and 'Give work' not in feedback
    assert 'No assignment' in projects('\x1b', *[curses.KEY_DOWN] * 4, '\n')


def test_empty_box_starts_only_one_planner(projects):
    assert 'Start work' in projects(curses.KEY_END, '\n')
    review = projects('g', *'Update the catalog.', '\n')
    assert '~/code/catalog' in review and 'read-only' in review and 'acme-new' in review
    opened = projects('y', 'y', 'g')
    assert opened.index('Work ') < opened.index('Planner') < opened.index('Seshat') < opened.index('Watch')
    assert 'Update the catalog.' in opened and 'Reserved' in opened
    assert 'Catalog' in projects('\x1b')
    assert 'Start work' in projects('?')
    assert 'INBOX' in projects('\x1b', 'p')


def test_long_feedback_cannot_be_approved_before_reading(projects):
    projects('\n', 'e', *('漢' * 177 + 'tail'), '\n')
    if 'Scroll' not in projects():
        projects('e', *('漢' * 177 + 'tail'), '\n')
    assert 'Scroll' in projects('y')
    view = projects(*[curses.KEY_DOWN] * 30)
    assert 'tail' in view and 'Suggest changes' in view
    assert 'Scroll' in projects('y')
    assert 'Feedback posted' not in projects('a')


def test_project_help_does_not_cancel_draft(projects):
    review = projects('\n', 'g', *'Test retries.', '\n')
    assert 'PROJECT HELP' in projects('?')
    assert projects('\x1b') == review
    assert 'Give work' in projects('n')
    assert 'Rejected' in projects('n', 'a')
    assert 'Rejected' in projects('\x1b', 'p', 'p', '\n')


def test_project_tabs_and_replies(projects):
    assert 'Choose a rollout date' in projects(curses.KEY_DOWN, '\n')
    assert 'Working' in projects('s', 'r', *'Tomorrow.', '\n')
    assert '1 need' in projects('s', '\x1b')
    assert '3 of 5 tasks complete' in projects(curses.KEY_DOWN, '\n')
    assert 'Terminal open' in projects('\x1b', curses.KEY_DOWN, '\n')
