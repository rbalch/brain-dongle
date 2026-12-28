import curses as c
import runpy
from unittest.mock import Mock

import pytest

from brain_dongle import dreamer


@pytest.mark.parametrize(('height', 'width'), [(24, 80), (22, 70)])
def test_demo(height, width, monkeypatch):
    monkeypatch.setenv('NO_COLOR', '1')
    screen = Mock()
    screen.getmaxyx.return_value = height, width
    app = runpy.run_path('scripts/demo.py')['DreamDemo']()

    def frame():
        screen.reset_mock()
        app.refresh()
        app.draw(screen, dreamer.tag_queue.QueueColors())
        for call in screen.addstr.call_args_list:
            y, x, line, _ = call.args
            assert 0 <= y < height and x + dreamer.tag_queue.cells(line) <= width
        return '\n'.join(call.args[2] for call in screen.addstr.call_args_list)

    assert '156 / 240 processed' in frame()
    app.key(' ')
    assert 'PAUSED' in frame()
    app.key(' ')
    for key, expected in [
        ('n', 'Waiting for the Spark'),
        (c.KEY_RIGHT, 'No recent update'),
        ('n', 'Failed'),
        ('n', 'Finished'),
        ('p', 'Failed'),
        ('r', '156 / 240 processed'),
    ]:
        app.key(key)
        assert expected in frame()
    app.key('2')
    assert 'fixture names' in frame()
    app.key('j')
    app.key('\n')
    assert 'file name' in frame()
    app.key('\x1b')
    app.key('\t')
    history = frame()
    assert '42 processed' in history and 'OK          0 processed' in history and 'ready' in history
    app.key('?')
    assert 'Example' in frame()
    screen.getmaxyx.return_value = 10, 40
    assert '70' in frame()
    assert app.key('q') is False


def test_pause_stops_polling_until_resume(monkeypatch):
    from itertools import count

    screen = Mock()
    screen.getmaxyx.return_value = 22, 70
    read = Mock(return_value=dreamer.Frame(['Run #4'], []))
    times = count(0, 6)
    monkeypatch.setattr(dreamer.time, 'monotonic', lambda: next(times))
    monkeypatch.setattr(c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(c, 'curs_set', lambda _: None)
    monkeypatch.setenv('NO_COLOR', '1')
    screen.get_wch.side_effect = [' ', c.error(), c.KEY_RESIZE, ' ', 'q']
    dreamer.Viewer(read).run(screen)
    assert read.call_count == 2
    screen.timeout.assert_called_with(-1)


def test_refresh_follows_selection_and_marks_a_lost_connection():
    row = dreamer.Row(2, ['Second'], ['Details'] * 100)
    first = dreamer.Row(1, ['First'], [])
    read = Mock(
        side_effect=[
            dreamer.Frame([], [row]),
            dreamer.Unavailable('Cannot read'),
            dreamer.Frame([], [first, row]),
            dreamer.Frame([], [first]),
        ]
    )
    app = dreamer.Viewer(read, 'activity')
    app.refresh()
    app.key('\n')
    app.refresh()
    assert 'Out of date' in app.error and app.frame.rows == [row]
    app.refresh()
    assert app.detail and app.index == 1 and not app.error
    screen = Mock()
    screen.getmaxyx.return_value = 22, 70
    app.draw(screen, dreamer.tag_queue.QueueColors())
    app.key(c.KEY_NPAGE)
    assert app.offset == 10
    app.refresh()
    assert app.notice and not app.detail and app.offset == 0 and app.index == 0
