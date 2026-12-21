"""Acceptance checks for the detached practice feed, using synthetic cases."""

import os
import re
import signal
import subprocess
import sys
import termios
import time

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import db, practice_prompts, practice_tags
from tests.conftest import CliEnv
from tests.test_sr_tag import Terminal, permissions, seed_permissions, tags

CHILD = """
import os, sys, time
from pathlib import Path
from brain_dongle import approval_gate, cli, systemone
clock = Path(os.environ['WATCH_CLOCK'])
calls = Path(os.environ['WATCH_CALLS'])
start = time.monotonic()
def monotonic():
    return start + float(clock.read_text())
time.monotonic = monotonic
approval_gate.model_transport = lambda cfg: None
approval_gate.transport_ready = lambda cfg, transport: True
def ask(self, state, questions):
    with calls.open('a') as stream:
        stream.write(repr(state) + '\\n')
    if calls.with_name('fail').exists():
        raise systemone.SystemOneError('synthetic failure')
    gate = calls.with_name('hold')
    while gate.exists():
        time.sleep(0.02)
    return {'delegate': {'probabilities': {'yes': 0.9, 'no': 0.1}}}
systemone.SystemOneClient.ask = ask
sys.exit(cli.main(['lab', 'watch', '--prompt', '2']))
"""


def insert_case(env: CliEnv, ident: str, command: str, age: int = 0) -> None:
    evidence = {'command': command, 'cwd': '/demo/orbit', 'branch': 'fix/ci-lock', 'tool': 'Bash'}
    with db.connect(env.url) as conn:
        conn.execute(
            'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint,created_at) '
            "values (%s,'observation','laptop','codex','session',%s,%s,%s,now()-(%s * interval '1 second'))",
            (ident, ident, Jsonb(evidence), ident, age),
        )


def setup(env: CliEnv) -> None:
    with db.connect(env.url) as conn:
        assert practice_prompts.save(conn, 'Synthetic version one', None) == 1
        assert practice_prompts.save(conn, 'Synthetic version two', 1) == 2
    insert_case(env, 'check', 'uv lock --check', 1)
    insert_case(env, 'upgrade', 'uv lock --upgrade', 2)


class Watch(Terminal):
    def __init__(self, env: CliEnv, width: int = 80):
        import fcntl
        import pty
        import struct

        self.master, self.slave = pty.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, width, 0, 0))
        self.before = termios.tcgetattr(self.slave)
        self.clock = env.root / 'clock'
        self.calls = env.root / 'calls'
        self.clock.write_text('0')
        self.calls.write_text('')
        env.config.write_text('decision_url = "http://synthetic.invalid"\ndecision_model = "synthetic-model"\n')
        self.process = subprocess.Popen(
            [sys.executable, '-c', CHILD],
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            env={
                **os.environ,
                'HOME': str(env.root),
                'TERM': 'xterm-256color',
                'NO_COLOR': '1',
                'WATCH_CLOCK': str(self.clock),
                'WATCH_CALLS': str(self.calls),
            },
            start_new_session=True,
        )
        self.output = ''

    def advance(self, seconds: int) -> str:
        self.clock.write_text(str(float(self.clock.read_text()) + seconds))
        time.sleep(0.3)
        return self.read()


def predict_key(screen: str) -> bytes:
    match = re.search(r'\[([^\]]+)\]\s*(?:predict|score)', screen, re.IGNORECASE)
    assert match, screen
    return match.group(1).encode()


def test_walkthrough(cli_env: CliEnv) -> None:
    setup(cli_env)
    seed_permissions(cli_env)
    before = permissions(cli_env)
    terminal = Watch(cli_env)
    try:
        screen = terminal.read()
        assert 'uv lock --check' in screen and 'uv lock --upgrade' in screen
        assert not terminal.calls.read_text()
        terminal.step(predict_key(screen))
        time.sleep(0.3)
        terminal.read()
        assert len(terminal.calls.read_text().splitlines()) == 1
        insert_case(cli_env, 'new', 'echo new arrival')
        terminal.advance(6)
        terminal.step(b'\n', 'uv lock --check')
        terminal.step(b'\x1b')
        terminal.step(b'p')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
        print(terminal.output)
    finally:
        terminal.close()
    assert [(row[0], row[2]) for row in tags(cli_env)] == [('check', 'ask')]
    assert permissions(cli_env) == before
    print('One local prediction, one practice correction, one new arrival; live permissions unchanged.')


@pytest.mark.parametrize('width', [48, 80])
def test_table_help_details_and_skip(cli_env: CliEnv, width: int) -> None:
    setup(cli_env)
    terminal = Watch(cli_env, width)
    try:
        screen = terminal.read()
        for heading in ('Agent', 'Command', 'Prediction', 'Confidence', 'Your tag'):
            assert heading.lower() in screen.lower()
        assert 'uv lock --check' in screen and 'uv lock --upgrade' in screen
        assert screen.count('│') >= 12
        assert not re.search(r'\d+(?:\.\d+)?%', screen)
        assert 'missing' in screen.lower() or 'unknown' in screen.lower()
        terminal.step(b'?', 'confidence', 'allow')
        terminal.step(b'\x1b')
        terminal.step(b'\n', 'uv lock --check')
        terminal.step(b'\x1b')
        terminal.step(b's')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert tags(cli_env) == []
    finally:
        terminal.close()


def test_refresh_and_queue_are_independent(cli_env: CliEnv) -> None:
    setup(cli_env)
    with db.connect(cli_env.url) as conn:
        practice_tags.Batch(conn, resume=False, limit=2, sample='recent')
        before = conn.execute('select * from practice_tag_state').fetchall()
    terminal = Watch(cli_env)
    try:
        initial = terminal.read()
        assert 'ingest' in initial.lower() and 'collect' in initial.lower()
        insert_case(cli_env, 'arrival', 'echo arrived')
        assert 'echo arrived' not in terminal.advance(4)
        assert 'echo arrived' in terminal.advance(2)
        assert not terminal.calls.read_text()
        terminal.step(b'p')
        terminal.step(b'u')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select * from practice_tag_state').fetchall() == before


def test_redirected_input_and_interrupt(cli_env: CliEnv) -> None:
    setup(cli_env)
    result = subprocess.run(
        [sys.executable, '-m', 'brain_dongle.cli', 'lab', 'watch'],
        input='',
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert 'interactive' in (result.stderr + result.stdout).lower()
    terminal = Watch(cli_env)
    try:
        terminal.read()
        os.killpg(terminal.process.pid, signal.SIGINT)
        terminal.process.wait(timeout=5)
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()


def test_concurrent_edit_does_not_overwrite(cli_env: CliEnv) -> None:
    setup(cli_env)
    terminal = Watch(cli_env)
    try:
        assert 'uv lock --check' in terminal.read()
        terminal.step(b'e')
        insert_case(cli_env, 'arrival', 'echo arrived')
        terminal.advance(6)
        with db.connect(cli_env.url) as conn:
            conn.execute(
                "insert into practice_tags (case_id,revision,answer,reason) values ('check',1,'allow','other terminal')"
            )
        terminal.advance(6)
        terminal.step(b'local reason\n')
        terminal.step(b'p')
        terminal.step(b'q')
        terminal.process.wait(timeout=5)
    finally:
        terminal.close()
    assert [(row[0], row[2], row[3]) for row in tags(cli_env)] == [('check', 'allow', 'other terminal')]


def test_prediction_is_scoped_to_version_and_fingerprint(cli_env: CliEnv) -> None:
    setup(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'insert into practice_predictions (case_id,fingerprint,model,prompt_id,probability_allow,result,latency_ms) '
            "values ('check','check','synthetic-model',1,0.42,'ask',1), "
            "('upgrade','obsolete','synthetic-model',2,0.73,'allow',1)"
        )
    terminal = Watch(cli_env)
    try:
        screen = terminal.read()
        assert '42%' not in screen and '73%' not in screen
        assert not terminal.calls.read_text()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_arrival_while_prediction_is_pending(cli_env: CliEnv) -> None:
    setup(cli_env)
    terminal = Watch(cli_env)
    gate = cli_env.root / 'hold'
    gate.touch()
    try:
        screen = terminal.read()
        terminal.step(predict_key(screen))
        deadline = time.monotonic() + 4
        while not terminal.calls.read_text() and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(terminal.calls.read_text().splitlines()) == 1
        insert_case(cli_env, 'new', 'echo arrival during prediction')
        terminal.advance(6)
        gate.unlink()
        time.sleep(0.4)
        terminal.read()
        terminal.step(b'\n', 'uv lock --check')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert len(terminal.calls.read_text().splitlines()) == 1
    finally:
        gate.unlink(missing_ok=True)
        terminal.close()


def test_missing_prompt_and_empty_feed(cli_env: CliEnv) -> None:
    result = subprocess.run(
        [sys.executable, '-m', 'brain_dongle.cli', 'lab', 'watch'],
        input='',
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode != 0
    assert 'interactive' in (result.stdout + result.stderr).lower()
    with db.connect(cli_env.url) as conn:
        practice_prompts.save(conn, 'Synthetic version one', None)
        practice_prompts.save(conn, 'Synthetic version two', 1)
    terminal = Watch(cli_env)
    try:
        screen = terminal.read()
        assert 'no cases' in screen.lower() or 'no practice cases' in screen.lower()
        assert 'collect' in screen.lower()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_collection_is_explicit(cli_env: CliEnv) -> None:
    from tests.test_sr_collect import seed_calls

    setup(cli_env)
    seed_calls(cli_env)
    terminal = Watch(cli_env)
    try:
        screen = terminal.read()
        with db.connect(cli_env.url) as conn:
            assert conn.execute('select count(*) from practice_cases').fetchone() == (2,)
        terminal.advance(12)
        with db.connect(cli_env.url) as conn:
            assert conn.execute('select count(*) from practice_cases').fetchone() == (2,)
        match = re.search(r'\[([^\]]+)\]\s*(?:collect|refresh)', screen, re.IGNORECASE)
        assert match, screen
        terminal.step(match.group(1).encode())
        time.sleep(0.4)
        terminal.read()
        with db.connect(cli_env.url) as conn:
            row = conn.execute('select count(*) from practice_cases').fetchone()
            assert row is not None and row[0] > 2
        assert not terminal.calls.read_text()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_temporary_database_failure_recovers(cli_env: CliEnv) -> None:
    setup(cli_env)
    terminal = Watch(cli_env)
    try:
        assert 'uv lock --check' in terminal.read()
        with db.connect(cli_env.url) as conn:
            conn.execute('alter table practice_cases rename to practice_cases_unavailable')
        try:
            failed = terminal.advance(6)
            assert any(word in failed.lower() for word in ('stale', 'failed', 'unavailable', 'error'))
        finally:
            with db.connect(cli_env.url) as conn:
                conn.execute('alter table practice_cases_unavailable rename to practice_cases')
        recovered = terminal.advance(12)
        assert 'uv lock --check' in recovered
        assert not terminal.calls.read_text()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_resize_keeps_selection_and_current_answer(cli_env: CliEnv) -> None:
    import fcntl
    import struct

    setup(cli_env)
    terminal = Watch(cli_env)
    try:
        assert 'uv lock --check' in terminal.read()
        terminal.step(b'p')
        fcntl.ioctl(terminal.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, 48, 0, 0))
        os.killpg(terminal.process.pid, signal.SIGWINCH)
        screen = terminal.read()
        assert 'ask' in screen.lower()
        terminal.step(b'\n', 'uv lock --check')
        terminal.step(b'\x1b')
        terminal.step(b'u')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()


def test_prediction_failure_has_no_automatic_retry(cli_env: CliEnv) -> None:
    setup(cli_env)
    terminal = Watch(cli_env)
    failure = cli_env.root / 'fail'
    failure.touch()
    try:
        screen = terminal.read()
        key = predict_key(screen)
        terminal.step(key)
        time.sleep(0.3)
        output = terminal.read()
        assert any(word in output.lower() for word in ('failed', 'error', 'unavailable'))
        assert len(terminal.calls.read_text().splitlines()) == 1
        terminal.advance(12)
        assert len(terminal.calls.read_text().splitlines()) == 1
        failure.unlink()
        terminal.step(key)
        time.sleep(0.3)
        terminal.read()
        assert len(terminal.calls.read_text().splitlines()) == 2
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_malformed_archive_input_is_data_and_prediction_is_quiet(cli_env: CliEnv) -> None:
    setup(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "update practice_cases set origin='archive', evidence=%s where id='check'", (Jsonb({'input': []}),)
        )
    terminal = Watch(cli_env)
    try:
        screen = terminal.read()
        assert 'unknown' in screen.lower()
        terminal.step(predict_key(screen))
        time.sleep(0.3)
        output = terminal.read()
        assert 'latency' not in output.lower()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


@pytest.mark.parametrize('width', [48, 80])
def test_feed_labels_missing_and_source_age(cli_env: CliEnv, width: int) -> None:
    setup(cli_env)
    terminal = Watch(cli_env, width)
    try:
        screen = terminal.read().lower()
        assert 'missing' in screen
        assert 'source age' in screen and 'unknown' in screen
        assert 'case age' in screen and 'pending' in screen
        assert 'uv lock --check' in screen and 'uv lock --upgrade' in screen
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


@pytest.mark.parametrize('width', [48, 80])
def test_shared_table_places_boundaries_for_each_row(width: int) -> None:
    from brain_dongle import review_menu

    class Canvas(review_menu.Demo):
        h = 24
        w = width
        mute = cyan = selected = green = gold = 0

        def __init__(self) -> None:
            self.cells = [[' '] * self.w for _ in range(self.h)]

        def put(self, y, x, text, style=0, limit=None) -> None:
            for offset, char in enumerate(text[:limit]):
                if 0 <= y < self.h and 0 <= x + offset < self.w:
                    self.cells[y][x + offset] = char

    canvas = Canvas()
    review_menu.Demo.table(
        canvas,
        6,
        1,
        width - 2,
        ('Agent', 'Command', 'Prediction', 'Confidence', 'Your tag')
        if width == 80
        else ('Agent', 'Command', 'Pred', 'Conf', 'Tag'),
        [('codex', 'uv lock --check', 'missing', '—', '—'), ('codex', 'uv lock --upgrade', 'missing', '—', '—')],
        (8, 18, 12, 12, 10) if width == 80 else (5, 18, 8, 4, 4),
        0,
        stretch=1,
        numeric=(3,),
    )
    rows = [''.join(row) for row in canvas.cells if 'uv lock --' in ''.join(row)]
    assert len(rows) == 2
    boundaries = [[i for i, char in enumerate(row) if char == '│'] for row in rows]
    assert len(boundaries[0]) == 6 and boundaries[0] == boundaries[1]
    assert '--check' in rows[0] and '--upgrade' in rows[1]
    assert all('missing' in row for row in rows)
    if width == 80:
        assert all(
            heading in ''.join(canvas.cells[7])
            for heading in ('Agent', 'Command', 'Prediction', 'Confidence', 'Your tag')
        )


def test_scrolling_table_does_not_overlap_footer() -> None:
    from brain_dongle import review_menu

    class Canvas(review_menu.Demo):
        h = 24
        w = 48
        mute = cyan = selected = green = gold = 0

        def __init__(self) -> None:
            self.cells = [[' '] * self.w for _ in range(self.h)]

        def put(self, y, x, text, style=0, limit=None) -> None:
            for offset, char in enumerate(text[:limit]):
                if 0 <= y < self.h and 0 <= x + offset < self.w:
                    self.cells[y][x + offset] = char

    canvas = Canvas()
    rows = [('codex', f'echo case-{i}', 'missing', '—', '—') for i in range(11)]
    bottom = review_menu.Demo.table(
        canvas,
        6,
        1,
        46,
        ('Agent', 'Command', 'Pred', 'Conf', 'Tag'),
        rows,
        (5, 18, 8, 4, 4),
        10,
        stretch=1,
        numeric=(3,),
    )
    assert bottom <= canvas.h - 3
    assert any('echo case-10' in ''.join(row) for row in canvas.cells)


def test_narrow_help_wraps_scrolls_and_keeps_selection(cli_env: CliEnv) -> None:
    import fcntl
    import struct

    setup(cli_env)
    terminal = Watch(cli_env, 48)
    try:
        terminal.read()
        terminal.step(b'\x1bOB')
        fcntl.ioctl(terminal.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 12, 48, 0, 0))
        os.killpg(terminal.process.pid, signal.SIGWINCH)
        terminal.read()
        output = terminal.step(b'?')
        output += terminal.step(b'j' * 18)
        for phrase in ('confidence is the', 'displayed choice', 'collects saved', 'undo reverses', 'esc closes'):
            assert phrase in output.lower(), (phrase, output)
        terminal.step(b'\x1b')
        terminal.step(b'\n', 'uv lock --upgrade')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


@pytest.mark.parametrize('action', ['tag', 'undo'])
def test_temporary_tag_write_failure_keeps_feed_and_allows_retry(cli_env: CliEnv, action: str) -> None:
    setup(cli_env)
    terminal = Watch(cli_env)
    try:
        assert 'uv lock --check' in terminal.read()
        if action == 'undo':
            terminal.step(b'p')
            assert len(tags(cli_env)) == 1
        with db.connect(cli_env.url) as conn:
            conn.execute('alter table practice_tags rename to practice_tags_unavailable')
        try:
            screen = terminal.step(b'p' if action == 'tag' else b'u')
            assert 'failed' in screen.lower() or 'unavailable' in screen.lower()
            assert terminal.process.poll() is None
        finally:
            with db.connect(cli_env.url) as conn:
                conn.execute('alter table practice_tags_unavailable rename to practice_tags')
        terminal.step(b'\n', 'uv lock --check')
        terminal.step(b'\x1b')
        terminal.step(b'p' if action == 'tag' else b'u')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        rows = tags(cli_env)
        assert len(rows) == (1 if action == 'tag' else 2)
        assert rows[-1][2] == ('ask' if action == 'tag' else None)
    finally:
        terminal.close()
