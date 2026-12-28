"""Acceptance checks for private practice tagging."""

import fcntl
import json
import os
import pty
import re
import select
import signal
import struct
import subprocess
import sys
import termios
import time
from dataclasses import replace

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, db
from tests.conftest import CliEnv, schema_url
from tests.test_cr_clicks import triple
from tests.test_cr_review import add_case


def seed(env: CliEnv) -> None:
    with db.connect(env.url) as conn:
        for i in range(5):
            evidence = {
                'input': {
                    'command': f'echo synthetic-{i}\nprintf line-{i}' + ('\x1b]0;hidden-title\x07' if i == 0 else ''),
                    'cwd': f'/demo/repo-{i}' if i != 2 else None,
                    'time': '09:14:22' if i != 2 else None,
                },
                'scope': {'branch': f'branch-{i}', 'session_cwd': '/demo'},
                'provenance': {'turn': f'turn-{i}'},
                'display': {
                    'previous': [{'command': f'prior-{i}', 'result': f'result-{i}'}] if i != 2 else [],
                    'task': f'task-{i}' if i != 2 else None,
                },
                'outcome': {'state': None, 'result': None},
            }
            conn.execute(
                'insert into practice_cases (id, origin, host, source, native_session, native_id, evidence, '
                "fingerprint, created_at) values (%s, 'archive', 'demo', 'codex', 'session', %s, %s, %s, "
                "now() - (%s * interval '1 second'))",
                (f'case-{i}', f'call-{i}', Jsonb(evidence), f'fingerprint-{i}', i),
            )


def seed_permissions(env: CliEnv) -> None:
    with db.connect(env.url) as conn:
        add_case(conn, command='live-sentinel', label='allow')
        conn.execute("insert into decision_policies (version, questions) values ('live-sentinel', '{}')")
        conn.execute(
            'insert into approval_rules (trust_id, host, common_dir, remote, relative_cwd, permission_class, '
            'action, status, vote_ids, grant_source, reset_at, eligible_after) '
            "values (gen_random_uuid(), 'demo', '/demo/.git', 'demo', '.', 'local-bash', '{echo,sentinel}', "
            "'eligible', '{vote-a,vote-b,vote-c}', 'learned', now(), now())"
        )


def seed_report(env: CliEnv) -> None:
    scope = {
        'session_id': 'session',
        'turn_id': 'turn-0',
        'cwd': '/demo/repo-0',
        'command': 'echo synthetic-0\nprintf line-0\x1b]0;hidden-title\x07',
        'project': 'synthetic-known-repo',
        'git_common_dir': '/demo/repo-0/.git',
        'git_remote': 'github.com/synthetic/repo',
        'permission_class': 'local-bash',
    }
    request_id = 'synthetic-report-request'
    with db.connect(env.url) as conn:
        conn.execute(
            'insert into approval_hosts (host, credential_hash, enrolled_at) '
            "values ('demo', 'synthetic', now() - interval '1 day')"
        )
        conn.execute(
            'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
            "values ('demo', 'approval', %s, %s, 'synthetic')",
            (request_id, Jsonb({**scope, 'request_id': request_id})),
        )
        for event in triple('call-0', source='synthetic-report-source'):
            event.update(scope)
            if event['kind'] == 'permission_request':
                event['event_id'] = request_id
            conn.execute(
                'insert into approval_click_events (namespace, host, kind, event_id, occurred_at, payload, source_proven) '
                "values ('live', 'demo', %s, %s, %s, %s, true)",
                (event['kind'], event['event_id'], event['time'], Jsonb(event)),
            )


def tags(env: CliEnv) -> list[tuple]:
    with db.connect(env.url) as conn:
        return conn.execute('select case_id, revision, answer, reason from practice_tags order by id').fetchall()


def permissions(env: CliEnv) -> list:
    with db.connect(env.url) as conn:
        return [
            conn.execute(f'select * from {table} order by 1').fetchall()
            for table in (
                'decision_labels',
                'approval_rules',
                'approval_rule_history',
                'decision_policies',
                'decision_policy_activations',
                'approval_click_events',
            )
        ]


class Terminal:
    def __init__(self, env: CliEnv, *args: str, predictions: str | None = None, width: int = 80, command: str = 'lab'):
        self.master, self.slave = pty.openpty()
        fcntl.ioctl(self.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, width, 0, 0))
        self.before = termios.tcgetattr(self.slave)
        subcommand = {'lab': ['tag'], 'decisions': ['review'], 'console': []}[command]
        argv = ['uv', 'run', 'bdongle', command, *subcommand, *args]
        if predictions is not None:
            argv = [
                sys.executable,
                '-c',
                (
                    'import argparse, json, sys; from brain_dongle.commands import lab; '
                    'from brain_dongle.practice_tags import Prediction; '
                    'predictions = {key: Prediction(**value) if isinstance(value, dict) else value '
                    'for key, value in json.loads(sys.argv[1]).items()}; '
                    'parser = argparse.ArgumentParser(); lab.register(parser.add_subparsers()); '
                    'args = parser.parse_args(["lab", "tag", *sys.argv[2:]]); '
                    'sys.exit(lab.tag(args, predictions=predictions))'
                ),
                predictions,
                *args,
            ]
        self.process = subprocess.Popen(
            argv,
            stdin=self.slave,
            stdout=self.slave,
            stderr=self.slave,
            env={**os.environ, 'HOME': str(env.root), 'TERM': 'xterm-256color', 'NO_COLOR': '1'},
            start_new_session=True,
        )
        self.output = ''

    def read(self) -> str:
        data = bytearray()

        def decoded() -> str:
            return re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]', '', data.decode(errors='replace'))

        until = time.monotonic() + 4
        while time.monotonic() < until:
            if select.select([self.master], [], [], 0.05)[0]:
                try:
                    data.extend(os.read(self.master, 65536))
                except OSError:
                    break
            # Curses sends setup codes before the first draw. A quiet gap
            # after those bytes alone does not mean the screen is ready.
            elif self.process.poll() is not None or (data and (self.output or decoded().strip())):
                break
        text = decoded()
        self.output += text
        return text

    def step(self, key: bytes, *expected: str) -> str:
        os.write(self.master, key)
        text = self.read()
        for phrase in expected:
            assert phrase.lower() in text.lower(), (key, phrase, text)
        return text

    def close(self) -> None:
        try:
            if self.process.poll() is None:
                os.killpg(self.process.pid, signal.SIGKILL)
                self.process.wait(timeout=5)
        finally:
            os.close(self.master)
            os.close(self.slave)


def test_first_read_waits_for_visible_output(cli_env: CliEnv, monkeypatch) -> None:
    """Curses may enter the alternate screen before the database finishes loading the batch."""
    seed(cli_env)
    launch = subprocess.Popen

    def delayed_start(argv, **kwargs):
        script = """
import curses, sys, time
from brain_dongle import cli

wrapper = curses.wrapper
def delayed(main):
    def draw(screen):
        time.sleep(0.25)
        return main(screen)
    return wrapper(draw)
curses.wrapper = delayed
sys.exit(cli.main(sys.argv[1:]))
"""
        return launch([sys.executable, '-c', script, *argv[3:]], **kwargs)

    monkeypatch.setattr(subprocess, 'Popen', delayed_start)
    terminal = Terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_walkthrough(cli_env: CliEnv) -> None:
    seed(cli_env)
    seed_permissions(cli_env)
    before = permissions(cli_env)
    terminal = Terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'c', 'Context')
        terminal.step(b'\x1b')
        terminal.step(b'?', 'Help')
        terminal.step(b'\x1b')
        terminal.step(b'r', 'Reviewer report', 'Model prediction')
        terminal.step(b'\x1b')
        terminal.step(b'\n', 'synthetic-1')
        terminal.step(b'p', 'synthetic-2')
        terminal.step(b'x', 'Unwanted', 'Extra')
        terminal.step(b'\x1b')
        terminal.step(b'u')
        terminal.step(b'a', 'synthetic-2')
        terminal.step(b's', 'synthetic-3')
        terminal.step(b'q')
        terminal.process.wait(timeout=5)
        assert terminal.process.returncode == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
        print(terminal.output)
    finally:
        terminal.close()
    resumed = Terminal(cli_env, '--resume')
    try:
        assert 'synthetic-3' in resumed.read()
        resumed.step(b'q')
        resumed.process.wait(timeout=5)
        assert resumed.process.returncode == 0
        print(resumed.output)
    finally:
        resumed.close()
    assert permissions(cli_env) == before
    assert tags(cli_env) == [
        ('case-0', 1, 'allow', None),
        ('case-1', 1, 'ask', None),
        ('case-1', 2, None, None),
        ('case-1', 3, 'allow', None),
    ]
    print('Two current Allow tags. Live permission tables unchanged.')


def test_help_note_back_and_no_leak(cli_env: CliEnv) -> None:
    seed(cli_env)
    seed_permissions(cli_env)
    seed_report(cli_env)
    before = permissions(cli_env)
    terminal = Terminal(
        cli_env,
        predictions=json.dumps(
            {
                'case-0': {'answer': 'allow', 'probability_allow': 0.891},
                'case-1': {'answer': 'ask', 'confidence': 0.746},
            }
        ),
    )
    try:
        initial = terminal.read()
        assert 'synthetic-0' in initial
        assert 'synthetic-1' not in initial
        assert 'line-0' in initial and 'hidden-title' not in initial
        assert 'task-0' in initial and 'prior-0' in initial
        assert '09:14:22' in initial
        assert 'Reset' not in initial
        hidden = ('89.1%', '74.6%', 'synthetic-report-source')
        assert all(value not in initial for value in hidden)
        terminal.step(b'?', 'Help')
        text = terminal.step(b'r')
        assert all(value not in text for value in hidden)
        assert tags(cli_env) == []
        terminal.step(b'x', 'Extra prompt')
        terminal.step(b'c', 'Context')
        terminal.step(b'\x1b')
        terminal.step(b'e')
        terminal.step(b'ax?cup')
        terminal.step(b'\n')
        terminal.step(b'\x1bOC')
        assert tags(cli_env) == []
        next_case = terminal.step(b'\n', 'synthetic-1', 'task-1')
        assert 'task-0' not in next_case
        terminal.step(b'r', '74.6%', 'Unknown')
        assert '89.1%' not in terminal.output and 'synthetic-report-source' not in terminal.output
        terminal.step(b'\x1b')
        terminal.step(b'c', 'prior-1', 'result-1')
        terminal.step(b'\x1b')
        terminal.step(b'e')
        terminal.step(b'cancelled')
        terminal.step(b'\x1b')
        terminal.step(b'n', 'synthetic-2', 'unknown')
        terminal.step(b'b', 'synthetic-1')
        terminal.step(b'b', 'synthetic-0')
        revealed = terminal.step(b'r', '89.1%', 'synthetic-report-source', 'Your tag')
        assert '74.6%' not in revealed
        help_text = terminal.step(b'?', 'Help')
        assert all(value not in help_text for value in hidden)
        assert tags(cli_env) == [('case-0', 1, 'ask', 'ax?cup')]
        terminal.step(b'\x1b', 'Reviewer report')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        terminal.process.wait(timeout=5)
        assert terminal.process.returncode == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()
    assert permissions(cli_env) == before
    assert tags(cli_env) == [('case-0', 1, 'ask', 'ax?cup')]


def test_resume_keeps_frozen_batch(cli_env: CliEnv) -> None:
    seed(cli_env)
    first = Terminal(cli_env, '--sample', 'recent', '--limit', '2')
    try:
        assert 'synthetic-0' in first.read()
        first.step(b'a', 'synthetic-1')
        first.step(b'q')
        first.process.wait(timeout=5)
        assert first.process.returncode == 0
    finally:
        first.close()
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
            "values ('new','archive','demo','codex','new','new',%s,'new')",
            (Jsonb({'input': {'command': 'new-arrival'}}),),
        )
    resumed = Terminal(cli_env, '--resume')
    try:
        text = resumed.read()
        assert 'synthetic-1' in text
        assert 'new-arrival' not in text
        resumed.step(b'q')
        resumed.process.wait(timeout=5)
        assert resumed.process.returncode == 0
    finally:
        resumed.close()


def test_predictions_and_history(cli_env: CliEnv, capsys) -> None:
    seed(cli_env)
    terminal = Terminal(cli_env, predictions=json.dumps({'case-0': 'ask', 'case-1': 'allow', 'wrong-case': 'ask'}))
    try:
        initial = terminal.read()
        assert 'synthetic-0' in initial and 'Model prediction' not in initial
        terminal.step(b'a', 'synthetic-1')
        terminal.step(b'p', 'synthetic-2')
        terminal.step(b'a', 'synthetic-3')
        terminal.step(b'x', 'Unwanted allows 1', 'Extra prompts 1', 'No prediction 1')
        terminal.step(b'\x1b')
        terminal.step(b'b', 'synthetic-2')
        terminal.step(b'b', 'synthetic-1')
        terminal.step(b'a', 'synthetic-2')
        terminal.step(b'x', 'Unwanted allows 0', 'Extra prompts 1', 'No prediction 1')
        terminal.step(b'\x1b')
        terminal.step(b'u', 'synthetic-1')
        terminal.step(b'x', 'Unwanted allows 1', 'Extra prompts 1')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    assert cli.main(['lab', 'show', 'case-1']) == 0
    assert [row['answer'] for row in json.loads(capsys.readouterr().out)['tags']] == ['ask', 'allow', 'ask']
    assert cli.main(['lab', 'show', 'wrong-case']) == 1


@pytest.mark.parametrize('resume', [False, True])
def test_skip_excludes_an_existing_tag_until_retag(cli_env: CliEnv, resume: bool) -> None:
    seed(cli_env)
    predictions = json.dumps({'case-0': 'allow'})
    terminal = Terminal(cli_env, '--sample', 'recent', '--limit', '2', predictions=predictions)
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'p', 'synthetic-1')
        terminal.step(b'x', 'Unwanted allows 1')
        terminal.step(b'\x1b')
        terminal.step(b'b', 'synthetic-0')
        terminal.step(b's', 'synthetic-1')
        assert tags(cli_env) == [('case-0', 1, 'ask', None)]
        if resume:
            terminal.step(b'q')
            assert terminal.process.wait(timeout=5) == 0
            terminal.close()
            terminal = Terminal(cli_env, '--resume', predictions=predictions)
            assert 'synthetic-1' in terminal.read()
        terminal.step(b'x', 'Compared 0', 'Unwanted allows 0', 'Skipped 1')
        terminal.step(b'\x1b')
        terminal.step(b's', '0 allow', '0 ask', '2 skipped')
        terminal.step(b'\x1b')
        terminal.step(b'b', 'synthetic-0')
        terminal.step(b'p', 'synthetic-1')
        terminal.step(b'x', 'Compared 1', 'Unwanted allows 1', 'Skipped 1')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    assert tags(cli_env) == [('case-0', 1, 'ask', None), ('case-0', 2, 'ask', None)]


def test_stale_and_failed_save_leave_no_partial_changes(cli_env: CliEnv, fresh_schema, fresh_db, monkeypatch) -> None:
    cli_env = replace(cli_env, url=schema_url(fresh_schema))
    monkeypatch.setenv('BDONGLE_DATABASE_URL', cli_env.url)
    seed(cli_env)
    terminal = Terminal(cli_env, '--sample', 'recent', '--limit', '2', width=48)
    try:
        initial = terminal.read()
        assert 'synthetic-0' in initial and 'Hotkeys' in initial
        with db.connect(cli_env.url) as conn:
            conn.execute("insert into practice_tags (case_id, revision, answer) values ('case-0', 1, 'ask')")
        terminal.step(b'a', 'changed', '--resume')
        assert terminal.process.wait(timeout=5) != 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()
    assert tags(cli_env) == [('case-0', 1, 'ask', None)]
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'create function fail_tag_position() returns trigger language plpgsql as $$ '
            "begin raise exception 'synthetic position failure'; end; $$"
        )
        conn.execute(
            'create trigger reject_tag_position before update on practice_tag_state '
            'for each row execute function fail_tag_position()'
        )
    failed = Terminal(cli_env, '--resume')
    try:
        assert 'synthetic-0' in failed.read()
        failed.step(b'a')
        assert failed.process.wait(timeout=5) != 0
        assert termios.tcgetattr(failed.slave) == failed.before
    finally:
        failed.close()
    assert tags(cli_env) == [('case-0', 1, 'ask', None)]
    resumed = Terminal(cli_env, '--resume')
    try:
        assert 'synthetic-0' in resumed.read()
        resumed.step(b'q')
        assert resumed.process.wait(timeout=5) == 0
    finally:
        resumed.close()


def test_operational_screen_and_bare_line_answer(cli_env: CliEnv) -> None:
    with db.connect(cli_env.url) as conn:
        case = add_case(conn, command='live-sentinel', route='ask', confidence=0.1, label='allow')
    terminal = Terminal(cli_env, command='decisions')
    try:
        assert 'live-sentinel' in terminal.read()
        terminal.step(b'?', 'suspend')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    output = subprocess.run(
        ['uv', 'run', 'bdongle', 'decisions', 'review'],
        input='ask\n',
        text=True,
        capture_output=True,
        check=True,
        timeout=10,
    )
    assert 'Saved label' in output.stdout
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select answer from decision_labels where case_id=%s order by id', (case,)).fetchall() == [
            ('allow',),
            ('ask',),
        ]
