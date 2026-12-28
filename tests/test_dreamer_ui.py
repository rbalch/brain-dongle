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
    assert '42 processed' in history and '0 processed' in history and 'ready' in history
    app.key('?')
    assert 'Example' in frame()
    screen.getmaxyx.return_value = 10, 40
    assert '70' in frame()
    assert app.key('q') is False
