"""Read the final terminal cells, including overwritten regions."""

import curses
import runpy
from unittest.mock import Mock

import pytest

from brain_dongle.review_menu import CaseDisplay, Context, SavedData, SavedReview


@pytest.fixture
def demo(monkeypatch):
    monkeypatch.setattr(curses, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(curses, 'curs_set', lambda _: None)
    monkeypatch.setattr(curses, 'has_colors', lambda: False)
    return runpy.run_path('scripts/demo.py')['Demo']


def render(app, width=128, height=36):
    canvas = [[' '] * width for _ in range(height)]

    def write(y, x, text, limit, style):
        assert '\n' not in text and '\t' not in text
        assert x + len(text[:limit]) <= width
        canvas[y][x : x + len(text[:limit])] = text[:limit]

    app.s.getmaxyx.return_value = height, width
    app.s.addnstr.side_effect = write
    app.draw()
    return '\n'.join(''.join(row) for row in canvas)


def test_long_queue_focus_and_resize(demo):
    app = demo(Mock(), 'long')
    wide = render(app)
    assert 'YOUR TAG' in wide and 'demo-send' in wide and '↳' in wide
    assert '96%' not in wide and '84%' not in wide
    app.key('f')
    focused = render(app)
    assert 'YOUR TAG' not in focused and 'demo-send' in focused
    app.key('f')
    app.key(curses.KEY_DOWN)
    assert app.index == 1 and not app.answers
    app.key(curses.KEY_UP)
    for width, height in ((80, 24), (48, 22)):
        frame = render(app, width, height)
        assert 'demo-report' in frame and 'laptop' in frame
        assert 'Allow' in frame and 'Skip' in frame and 'Hotkeys' in frame
        app.key(curses.KEY_END)
        assert 'Effect' in render(app, width, height)
        app.key(curses.KEY_HOME)
    assert not app.answers


def test_four_paragraph_task_and_multiline_command(demo):
    app = demo(Mock(), 'long')
    render(app)
    app.move(3)
    frame = render(app, 80, 24)
    assert '--replace-baseline' in frame and 'PgDn' in frame
    app.key(curses.KEY_NPAGE)
    app.key(curses.KEY_END)
    assert 'approved images' in render(app, 80, 24)
    last = render(app, 48, 22)
    assert 'replace the approved' in last and 'images.' in last
    app.move(1)
    assert 'const checks' in render(app, 48, 22)
    rest = []
    while app.scroll < app.scroll_max:
        app.key(curses.KEY_NPAGE)
        rest.append(render(app, 48, 22))
    assert 'break' in ''.join(rest)
    app.key('p')
    assert app.answers == {4: 1}


def test_saved_queue_keeps_other_cases_private(demo):
    cases = [CaseDisplay(f'id{i}', '', f'echo private-{i}', 'secret report', 'Allow', '77%') for i in range(12)]
    contexts = [
        Context('Codex', f'host-{i}', 'repo', 'branch', '/demo', '12:00:00', f'task-{i}', (), '') for i in range(12)
    ]
    save = Mock()
    app = SavedReview(Mock(), SavedData(cases, contexts), 9, {}, {}, set(), save, Mock(), None)
    screen = render(app)
    assert 'YOUR TAG' in screen and 'private-9' in screen and 'task-9' in screen
    assert all(s not in screen for s in ('private-8', 'task-8', 'host-8', 'secret report', '77%'))
    app.key('f')
    app.key(curses.KEY_END)
    save.assert_not_called()
    app.key('p')
    save.assert_called_once_with(9, 1, None, 10)


@pytest.mark.parametrize('width', [33, 65, 115])
def test_soft_wrap_preserves_command_and_line_numbers(width):
    from brain_dongle.tag_queue import cells, wrapped

    command = '  echo --one   --two\n\n    command ' + '例' * 200 + ' && demo-send\n'
    rows = list(wrapped(command, width))
    restored = ''.join(('\n' if i and row.label != '↳' else '') + row.text for i, row in enumerate(rows))
    assert restored == command
    assert [row.label for row in rows if row.label != '↳'] == ['1', '2', '3', '4']
    for row in rows:
        assert cells(row.text) <= width
        assert command.startswith(row.text, row.offset)


def test_changed_flag_highlight_tracks_only_the_changed_occurrence(demo):
    app = demo(Mock(), 'review')
    command = 'echo --upgrade ' + 'x' * 27 + ' --upgrade'
    start = command.rindex('--upgrade')
    app.data.cases[0] = ('Check', '', command, '', '', '')
    app.data.highlight_spans = {0: (start, len(command))}
    frame = render(app, 48, 22)
    marks = [
        (y, text)
        for call in app.s.addnstr.call_args_list
        for y, _, text, _, style in [call.args]
        if style & curses.A_REVERSE and '--upgrade' in text
    ]
    occurrences = [y for y, line in enumerate(frame.splitlines()) if '--upgrade' in line]
    assert len(occurrences) == 2
    assert marks == [(occurrences[-1], '--upgrade')]


def test_queue_uses_neutral_surfaces_and_small_color_accents(monkeypatch):
    from brain_dongle.tag_queue import QueueColors, colors

    pairs = {}
    monkeypatch.setattr(curses, 'init_pair', lambda i, fg, bg: pairs.update({i: (fg, bg)}))
    monkeypatch.setattr(curses, 'color_pair', lambda i: i)
    monkeypatch.setattr(curses, 'COLOR_PAIRS', 64, raising=False)
    monkeypatch.setattr(curses, 'COLORS', 8, raising=False)
    assert colors() == QueueColors() and not pairs
    monkeypatch.setattr(curses, 'COLORS', 256)
    indexed = colors()
    assert all(0 <= i < 256 for pair in pairs.values() for i in pair)
    # Use the grayscale ramp for every background, even selected rows.
    assert all(232 <= bg <= 255 for _, bg in pairs.values())
    assert pairs[indexed.choice][1] != pairs[indexed.option][1]
    assert [pairs[i][0] for i in (indexed.key, indexed.flag, indexed.warning)] == [151, 216, 222]
    monkeypatch.setattr(curses, 'COLORS', 1 << 24)
    direct = colors()
    assert pairs[direct.key] == (0xA4CBA6, 0x121413)
    assert pairs[direct.panel] == (0xE4E5DE, 0x191B1A)
    assert pairs[direct.choice] == (0xC2E3BD, 0x303C32)
    assert pairs[direct.flag][0] == 0xE9A873
    assert pairs[direct.warning][0] == 0xE9CF83


@pytest.mark.parametrize('count', [1, 80])
def test_narrow_saved_wrapper_keeps_time_and_scope(demo, count):
    ctx = Context('Codex wrapper', 'laptop', 'repo', 'topic', 'unknown', '10:05:40', 'test', (), '', '/demo/widget')
    case = CaseDisplay('id', '', 'check()\n' * count, '', '', '')
    app = SavedReview(Mock(), SavedData([case], [ctx]), 0, {}, {}, set(), Mock(), Mock(), None)
    frame = render(app, 48, 22)
    for part in ('Codex wrapper', '10:05:40', '/demo/widget'):
        assert part in frame


def test_combining_mark_does_not_shift_a_flag(demo):
    app = demo(Mock(), 'review')
    command = 'echo cafe\u0301 --ok && do'
    app.data.cases[0] = ('Check', '', command, '', '', '')
    render(app, 80, 24)
    # Curses places the combining accent in the preceding cell. Never repaint
    # command fragments at positions calculated from Python string lengths.
    writes = [call.args[2] for call in app.s.addnstr.call_args_list if call.args[0] == 4]
    assert command in writes and '--ok' not in writes and '&&' not in writes


def test_help_preserves_scroll(demo):
    app = demo(Mock(), 'long')
    app.move(3)
    render(app)
    app.key(curses.KEY_NPAGE)
    before = render(app)
    assert app.scroll > 0
    app.key('?')
    assert 'Help' in render(app)
    app.key('\x1b')
    assert render(app) == before
