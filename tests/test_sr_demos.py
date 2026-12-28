"""Exercise the synthetic demo through its terminal entry point."""

import fcntl
import os
import pty
import re
import select
import signal
import struct
import subprocess
import termios
import time


def test_walkthrough(tmp_path):
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
    before = termios.tcgetattr(slave)
    env = {**os.environ, 'HOME': str(tmp_path), 'TERM': 'xterm-256color'}
    process = subprocess.Popen(
        ['make', 'demo'],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        start_new_session=True,
    )
    output = bytearray()

    def read():
        chunk = bytearray()
        deadline = time.monotonic() + 0.4
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.05)[0]:
                try:
                    chunk.extend(os.read(master, 65536))
                except OSError:
                    break
        output.extend(chunk)
        return re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]', '', chunk.decode(errors='replace'))

    def step(key, *expected):
        os.write(master, key)
        text = read()
        for phrase in expected:
            assert phrase in text, (key, phrase, text)

    try:
        initial = read()
        assert 'uv lock --check' in initial and 'DEMO' in initial
        step(b'5', 'Dreamer', '156 / 240 processed')
        step(b'2', 'fixture names')
        step(b'j', 'Held')
        step(b'\n', 'file name')
        step(b'\x1b')
        step(b'\x1b', 'uv lock --check')
        step(b'?', 'Help', 'Tag requests')
        step(b'r', 'reviewer can approve an upgrade', 'prompt. Tag it Ask')
        step(b'x', 'Unwanted allow', 'Extra prompt', 'tests.')
        step(b'\x1b', 'uv lock --check')
        step(b'\x1b')
        step(b'v', 'Switch screen', 'Check sources')
        step(b'\x1bOB', 'Check sources')
        step(b'\n', 'Check sources', 'travel')
        step(b'\x1b', 'Tag requests', 'uv lock --check')
        step(b'\n', 'upgrade', 'Lockfile out of date')
        step(b'\x1bOC', 'Prompt me first')
        step(b'\n', 'Case 2', 'Prompt me first')
        step(b'x', 'Unwanted allows 1', 'Extra prompts 0', 'uv lock --upgrade')
        step(b'\x1b', 'uv run pytest')
        step(b's', 'Case 3', 'Skip')
        step(b's')
        step(b's', '1 allow', '1 ask', '3 skipped')
        step(b'\x1b', '5 of 5')
        step(b'2', 'Check sources')
        step(b'\x1bOB', 'travel')
        step(b'\n', 'travel  /  Codex', 'Last pull missed')
        step(b'\x1b', 'Check sources')
        step(b'3', 'Compare prompts', 'uv lock --upgrade')
        step(b'\n', 'Old prediction   Allow', 'New prediction   Ask', 'Example tag      Ask')
        step(b'\x1b', 'Compare prompts')
        step(b'4', 'Side feed', 'uv lock --check')
        step(b'p', 'Case 1', 'Prompt me first')
        step(b'1', '5 of 5', 'Your tag   Skip')
        for _ in range(4):
            step(b'b')
        step(b'r', 'Reviewer report', 'Model prediction     Allow', 'Your tag             Ask')
        step(b'\x1b', '1 of 5', 'Your tag   Ask')
        step(b'q')
        process.wait(timeout=5)
        read()
        text = output.decode(errors='replace')
        print(text)
        assert process.returncode == 0
        assert 'DEMO' in text
        assert 'uv lock --check' in text
        assert 'upgrade' in text
        assert termios.tcgetattr(slave) == before
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()
        os.close(master)
        os.close(slave)


def test_synthetic_state_and_isolation(tmp_path, monkeypatch):
    """Navigation, edits and examples use only the supplied practice data."""
    import importlib.util
    import socket
    from unittest.mock import Mock

    monkeypatch.setenv('HOME', str(tmp_path))
    sentinel = tmp_path / 'sentinel'
    sentinel.write_text('unchanged')
    monkeypatch.setattr(socket, 'socket', Mock(side_effect=AssertionError('network')))
    monkeypatch.setattr(subprocess, 'Popen', Mock(side_effect=AssertionError('child')))
    spec = importlib.util.spec_from_file_location('demo', 'scripts/demo.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(module.c, 'curs_set', lambda _: None)
    monkeypatch.setattr(module.c, 'has_colors', lambda: False)
    app = module.Demo(Mock(), 'review')
    app.small = False
    app.dialog_max = 20
    assert app.index == app.choice == 0
    app.key('\n')
    assert app.key('p') == ('tag', 1, 1)
    assert app.answers == {0: 0, 1: 1}
    assert 'Unwanted allows 1' in ' '.join(app.mistakes())
    app.key('u')
    assert app.answers == {0: 0}
    app.key('e')
    for key in '?v123':
        app.key(key)
    app.key('\n')
    assert app.notes[1] == '?v123'
    app.key('4')
    app.key('p')
    app.key('1')
    assert app.answers[0] == 1
    app.key('?')
    app.key('x')
    app.key('\x1b')
    assert app.answers[0] == 1
    app.key('0')
    assert app.answers == {} and app.index == app.choice == 0
    app.key('r')
    assert app.popup == 'Reveal'
    app.key('\x1b')
    app.key('n')
    app.key('p')
    app.key('a')
    assert 'Extra prompts 1' in ' '.join(app.mistakes())
    app.key('s')
    app.key('a')
    assert 'No prediction 1' in ' '.join(app.mistakes())
    app.key('3')
    app.key(module.c.KEY_RIGHT)
    assert app.variant == 2
    app.key('d')
    assert not app.changes
    app.key('\n')
    assert app.popup == 'Case details'
    app.key('\x1b')
    app.key('\x1b')
    assert app.page == 0
    app.key('v')
    app.key(module.c.KEY_DOWN)
    app.key('\n')
    assert app.page == 1
    app.key('\n')
    assert app.popup == 'Evidence'
    app.key('\x1b')
    app.key('\x1b')
    assert app.page == 0
    assert sentinel.read_text() == 'unchanged'


def test_redirected_input():
    result = subprocess.run(['make', 'demo'], input='', capture_output=True, text=True, check=False)
    assert result.returncode != 0
    assert 'Open the demo in an interactive terminal.' in result.stdout + result.stderr


def test_direct_targets_and_terminal_restore(tmp_path):
    for target, title in [
        ('demo-review', 'Tag requests'),
        ('demo-long', 'demo-report'),
        ('demo-coverage', 'Check sources'),
        ('demo-compare', 'Compare prompts'),
        ('demo-feed', 'Side feed'),
        ('demo-dreamer', 'Dreamer'),
    ]:
        for interrupt in (False, True):
            master, slave = pty.openpty()
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 22, 48, 0, 0))
            before = termios.tcgetattr(slave)
            env = {**os.environ, 'HOME': str(tmp_path), 'TERM': 'xterm-256color', 'NO_COLOR': '1'}
            process = subprocess.Popen(
                ['make', target], stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True
            )
            try:
                output = bytearray()
                deadline = time.monotonic() + 5
                while title.encode() not in output and time.monotonic() < deadline:
                    if select.select([master], [], [], 0.1)[0]:
                        output.extend(os.read(master, 65536))
                assert title.encode() in output
                assert b'DEMO' in output
                fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 20, 40, 0, 0))
                os.killpg(process.pid, signal.SIGWINCH)
                time.sleep(0.1)
                if interrupt:
                    os.killpg(process.pid, signal.SIGINT)
                else:
                    os.write(master, b'q')
                process.wait(timeout=5)
                assert termios.tcgetattr(slave) == before
            finally:
                if process.poll() is None:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait()
                os.close(master)
                os.close(slave)


def test_screen_rendering(monkeypatch):
    import importlib.util
    from unittest.mock import Mock

    spec = importlib.util.spec_from_file_location('demo', 'scripts/demo.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(module.c, 'curs_set', lambda _: None)
    monkeypatch.setattr(module.c, 'has_colors', lambda: False)
    screen = Mock()
    screen.getmaxyx.return_value = (22, 48)
    writes = []
    screen.addnstr.side_effect = lambda y, x, text, width, style: writes.append((y, x, text[:width]))
    app = module.Demo(screen, 'review')
    app.draw()
    text = ' '.join(item[2] for item in writes)
    assert 'DEMO' in text and 'Hotkeys' in text and 'uv lock --check' in text
    assert '96%' not in text
    assert all(word in text for word in ('Allow', 'Prompt', 'Skip'))
    writes.clear()
    app.key('4')
    app.draw()
    text = ' '.join(item[2] for item in writes)
    assert '--check' in text and '--upgrade' in text
    writes.clear()
    screen.getmaxyx.return_value = (21, 47)
    app.draw()
    assert 'resize' in ' '.join(item[2] for item in writes).lower()


def test_shared_renderer_uses_supplied_data(monkeypatch):
    import importlib
    from types import SimpleNamespace
    from unittest.mock import Mock

    review_menu = importlib.import_module('brain_dongle.review_menu')

    monkeypatch.setattr(review_menu.c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(review_menu.c, 'curs_set', lambda _: None)
    monkeypatch.setattr(review_menu.c, 'has_colors', lambda: False)
    data = SimpleNamespace(cases=[('Only', 'Example', 'synthetic command', 'Unknown', 'Unavailable', '')])
    app = review_menu.Demo(Mock(), 'review', data)
    assert app.data is data


def test_help_scroll_cancel_and_missing_evidence(monkeypatch):
    import importlib.util
    from unittest.mock import Mock

    spec = importlib.util.spec_from_file_location('demo', 'scripts/demo.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(module.c, 'curs_set', lambda _: None)
    monkeypatch.setattr(module.c, 'has_colors', lambda: False)
    app = module.Demo(Mock(), 'review')
    app.small = False
    app.dialog_max = 10
    app.key('c')
    app.key(module.c.KEY_DOWN)
    assert app.dialog_scroll == 1
    app.key('?')
    app.key(module.c.KEY_RIGHT)
    app.key('r')
    app.key('x')
    app.key('c')
    assert app.answers == {}
    app.key('\x1b')
    assert app.popup == 'Context' and app.dialog_scroll == 1
    app.key('\x1b')
    app.key('e')
    for key in '?v123':
        app.key(key)
    app.key('\x1b')
    assert app.notes == {} and app.page == 0
    app.key('n')
    app.key('n')
    app.key('r')
    assert module.CASES[app.index][3] == 'Unknown'
    app.key('\x1b')
    app.key('n')
    app.key('n')
    app.key('a')
    assert 'No prediction 1' in ' '.join(app.mistakes())


def test_table_borders_at_both_terminal_widths(monkeypatch):
    import importlib.util
    from unittest.mock import Mock

    spec = importlib.util.spec_from_file_location('demo', 'scripts/demo.py')
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module.c, 'set_escdelay', lambda _: None)
    monkeypatch.setattr(module.c, 'curs_set', lambda _: None)
    monkeypatch.setattr(module.c, 'has_colors', lambda: False)
    for width, height in ((48, 22), (80, 24)):
        for page in ('coverage', 'compare', 'feed'):
            screen = Mock()
            screen.getmaxyx.return_value = (height, width)
            writes = []
            screen.addnstr.side_effect = lambda y, x, text, limit, style, out=writes: out.append((y, x, text[:limit]))
            app = module.Demo(screen, page)
            app.draw()
            borders = {}
            for y, x, text in writes:
                if text == '│':
                    borders.setdefault(y, []).append(x)
            rows = [positions for positions in borders.values() if len(positions) >= 4]
            assert len(rows) >= 2
            assert all(row == rows[0] for row in rows)


def test_offline_launch_without_writes(tmp_path):
    home = tmp_path / 'home'
    cache = tmp_path / 'cache'
    project_env = tmp_path / 'environment'
    home.mkdir()
    cache.mkdir()
    env = {
        **os.environ,
        'HOME': str(home),
        'UV_CACHE_DIR': str(cache),
        'UV_PROJECT_ENVIRONMENT': str(project_env),
        'UV_OFFLINE': '1',
        'TERM': 'xterm-256color',
    }
    for target in ('demo', 'demo-review', 'demo-long', 'demo-coverage', 'demo-compare', 'demo-feed'):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 80, 0, 0))
        process = subprocess.Popen(
            ['make', target], stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True
        )
        try:
            output = bytearray()
            deadline = time.monotonic() + 10
            while b'DEMO' not in output and process.poll() is None and time.monotonic() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    try:
                        output.extend(os.read(master, 65536))
                    except OSError:
                        break
            assert b'DEMO' in output, output.decode(errors='replace')
            os.write(master, b'q')
            process.wait(timeout=5)
            assert process.returncode == 0
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            os.close(master)
            os.close(slave)
        assert list(home.iterdir()) == []
        assert list(cache.iterdir()) == []
        assert not project_env.exists()


def test_demo_scores_five_without_sending_the_wrapper(monkeypatch):
    from runpy import run_path
    from unittest.mock import Mock

    demo = run_path('scripts/demo.py')
    for name in ('set_escdelay', 'curs_set', 'has_colors'):
        monkeypatch.setattr(demo['c'], name, Mock(return_value=False))
    screen = Mock()
    screen.getmaxyx.return_value = (22, 48)
    app = demo['Demo'](screen, 'review')
    app.draw()
    for key in 'apas':
        app.key(key)
    app.draw()
    assert 'Codex wrapper' in str(screen.addnstr.call_args_list)
    app.key(demo['c'].KEY_NPAGE)
    assert app.scroll > 0
    app.key('u')
    assert app.index == 3 and 3 not in app.answers
    app.key('s')
    app.key('a')
    report = '\n'.join(app.mistakes())
    assert 'Unwanted allows 1 of 1' in report
    assert 'Extra prompts 1 of 2' in report
    assert report.index('uv lock --upgrade') < report.index('uv run pytest') < report.index('uv lock --check')
    assert 'Skipped' in report and 'Codex wrapper' in report
