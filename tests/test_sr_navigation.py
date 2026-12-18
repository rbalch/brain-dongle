"""Private view navigation at the terminal boundary."""

import fcntl
import os
import signal
import struct
import sys
import termios
import time
from unittest.mock import patch

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import db, practice_prompts
from tests.conftest import CliEnv
from tests.test_sr_tag import Terminal, permissions, seed, seed_permissions, tags
from tests.test_sr_watch import insert_case


def table_snapshot(env: CliEnv) -> dict[str, list[tuple]]:
    with db.connect(env.url) as conn:
        rows = conn.execute(
            'select tablename from pg_tables where schemaname=current_schema() '
            "and (tablename like 'practice\\_%' escape '\\' or tablename like 'decision\\_%' escape '\\' "
            "or tablename like 'approval\\_%' escape '\\') order by tablename"
        ).fetchall()
        from psycopg import sql

        return {
            name: conn.execute(
                sql.SQL('select to_jsonb(t)::text from {} t order by 1').format(sql.Identifier(name))
            ).fetchall()
            for (name,) in rows
        }


def saved_run(env: CliEnv) -> None:
    snapshot = {
        'model': 'synthetic',
        'threshold': 0.5,
        'prompts': [1, 2],
        'instructions': ['Original synthetic prompt', 'Revised synthetic prompt'],
        'cases': [],
    }
    with db.connect(env.url) as conn:
        row = conn.execute("select evidence from practice_cases where id='case-0'").fetchone()
        assert row is not None
        evidence = row[0]
        snapshot['cases'] = [
            {
                'id': 'case-0',
                'origin': 'archive',
                'host': 'demo',
                'evidence': evidence,
                'fingerprint': 'fingerprint-0',
                'revision': 1,
                'tag': 'ask',
                'predictions': [
                    {'result': 'allow', 'probability': 0.9, 'latency_ms': 1},
                    {'result': 'ask', 'probability': 0.1, 'latency_ms': 1},
                ],
            }
        ]
        conn.execute('insert into practice_comparisons (snapshot) values (%s)', (Jsonb(snapshot),))


def checked_terminal(env: CliEnv, *args: str, entry: tuple[str, ...] | None = None) -> Terminal:
    """Fail the child if navigation invokes model inference or collection."""
    original = __import__('subprocess').Popen
    clock = env.root / 'navigation-clock'
    clock.write_text('0')

    def start(argv, **kwargs):
        script = (
            'import os, sys, time; from pathlib import Path; from brain_dongle import cli, practice_cases, systemone; '
            'clock = Path(os.environ["NAVIGATION_CLOCK"]); start = time.monotonic(); '
            'time.monotonic = lambda: start + float(clock.read_text()); '
            'def_forbidden = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("unexpected call")); '
            'practice_cases.collect = def_forbidden; systemone.SystemOneClient.ask = def_forbidden; '
            'sys.exit(cli.main(sys.argv[1:]))'
        )
        kwargs['env']['NAVIGATION_CLOCK'] = str(clock)
        return original([sys.executable, '-c', script, *(entry or tuple(argv[3:]))], **kwargs)

    with patch('subprocess.Popen', side_effect=start):
        return Terminal(env, *args)


def test_walkthrough(cli_env: CliEnv) -> None:
    seed(cli_env)
    seed_permissions(cli_env)
    saved_run(cli_env)
    before = permissions(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        print(terminal.read())
        print(terminal.step(b'\x1bOC'))  # Select Ask without saving.
        print(terminal.step(b'v', 'Menu'))
        print(terminal.step(b'\x1bOB'))
        print(terminal.step(b'\n', 'Sources'))
        print(terminal.step(b'3', 'Compare'))
        print(terminal.step(b'4', 'Feed'))
        print(terminal.step(b'?', 'Help'))
        print(terminal.step(b'\x1b'))
        print(terminal.step(b'\x1b', 'synthetic-0'))
        assert tags(cli_env) == []
        print(terminal.step(b'\n', 'synthetic-1'))
        print(terminal.step(b'q'))
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()
    assert tags(cli_env) == [('case-0', 1, 'ask', None)]
    assert permissions(cli_env) == before
    print('Same case and unsaved Ask returned; no model calls; tag count unchanged until Enter.')


def test_missing_views_and_literal_note(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'e')
        terminal.step(b'v1234?')
        terminal.step(b'\n')
        terminal.step(b'3', 'compare')
        terminal.step(b'4', 'feed')
        terminal.step(b'1', 'synthetic-0')
        terminal.step(b'a', 'synthetic-1')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    assert tags(cli_env) == [('case-0', 1, 'allow', 'v1234?')]


@pytest.mark.parametrize('entry', [('lab', 'coverage'), ('lab', 'compare', '--show', '1'), ('lab', 'watch')])
def test_each_entry_can_switch_without_writes(cli_env: CliEnv, entry: tuple[str, ...]) -> None:
    seed(cli_env)
    saved_run(cli_env)
    seed_permissions(cli_env)
    starter = checked_terminal(cli_env, '--limit', '5')
    try:
        starter.read()
        starter.step(b'q')
        assert starter.process.wait(timeout=5) == 0
    finally:
        starter.close()
    before = table_snapshot(cli_env)
    terminal = checked_terminal(cli_env, entry=entry)
    try:
        terminal.read()
        terminal.step(b'1', 'synthetic-0')
        terminal.step(b'2', 'Sources')
        terminal.step(b'3', 'Compare')
        terminal.step(b'4', 'Feed')
        terminal.step(b'\x1b', 'synthetic-0')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()
    after = table_snapshot(cli_env)
    assert after == before


def test_feed_correction_and_outside_case_preserve_batch(cli_env: CliEnv) -> None:
    seed(cli_env)
    saved_run(cli_env)
    seed_permissions(cli_env)
    live_before = permissions(cli_env)
    with db.connect(cli_env.url) as conn:
        prompt = practice_prompts.baseline(conn)
        conn.execute(
            'insert into practice_predictions (case_id, fingerprint, model, prompt_id, probability_allow, result, latency_ms) '
            "values ('case-0', 'fingerprint-0', '', %s, 0.9, 'allow', 1)",
            (prompt,),
        )
        frozen = conn.execute('select snapshot from practice_comparisons').fetchone()
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'4', 'Feed')
        terminal.step(b'p')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [('case-0', 'ask')]
        terminal.step(b'1', 'synthetic-0')
        terminal.step(b'x', 'Compared 1', 'Unwanted allows 1', 'Extra prompts 0')
        terminal.step(b'\x1b')
        terminal.step(b'u')
        assert tags(cli_env)[-1][2] is None
        insert_case(cli_env, 'outside', 'echo outside')
        terminal.step(b'4', 'Feed')
        (cli_env.root / 'navigation-clock').write_text('6')
        time.sleep(0.3)
        terminal.read()
        terminal.step(b'n')
        terminal.step(b'\n', 'outside')
        terminal.step(b'1')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select case_ids from practice_tag_state').fetchone()
        assert row is not None and len(row[0]) == 5 and 'outside' not in row[0]
        assert conn.execute('select snapshot from practice_comparisons').fetchone() == frozen
    assert permissions(cli_env) == live_before


def test_resize_and_interrupt_restore_terminal(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'4', 'Feed')
        fcntl.ioctl(terminal.slave, termios.TIOCSWINSZ, struct.pack('HHHH', 30, 100, 0, 0))
        os.killpg(terminal.process.pid, signal.SIGWINCH)
        terminal.read()
        terminal.step(b'\x1b', 'synthetic-0')
        os.killpg(terminal.process.pid, signal.SIGINT)
        terminal.process.wait(timeout=5)
        assert termios.tcgetattr(terminal.slave) == terminal.before
    finally:
        terminal.close()


def test_feed_undo_uses_edited_case_after_focus_moves(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        terminal.read()
        terminal.step(b'a', 'synthetic-1')
        terminal.step(b'4', 'Feed')
        terminal.step(b'p')
        terminal.step(b'\x1bOB')
        terminal.step(b'1', 'synthetic-1')
        terminal.step(b'u')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [
            ('case-0', 'allow'),
            ('case-0', 'ask'),
            ('case-0', 'allow'),
        ]
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_feed_case_opens_without_batch_and_can_be_tagged(cli_env: CliEnv) -> None:
    insert_case(cli_env, 'outside', 'echo outside')
    with db.connect(cli_env.url) as conn:
        practice_prompts.baseline(conn)
    terminal = checked_terminal(cli_env, entry=('lab', 'watch'))
    try:
        assert 'outside' in terminal.read()
        terminal.step(b'\n', 'outside')
        terminal.step(b'p')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [('outside', 'ask')]
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_tag_state').fetchone() == (0,)


def test_unseen_concurrent_tag_is_not_overwritten_on_return(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        screen = ''
        deadline = time.monotonic() + 20
        while 'synthetic-0' not in screen and time.monotonic() < deadline and terminal.process.poll() is None:
            screen += terminal.read()
        assert 'synthetic-0' in screen
        terminal.step(b'4', 'Feed')
        with db.connect(cli_env.url) as conn:
            conn.execute("insert into practice_tags (case_id, revision, answer) values ('case-0', 1, 'ask')")
        terminal.step(b'1', 'synthetic-0')
        terminal.step(b'a', 'changed')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [('case-0', 'ask')]
    finally:
        terminal.close()


def test_watch_without_prompt_shows_creation_command(cli_env: CliEnv) -> None:
    before = table_snapshot(cli_env)
    terminal = checked_terminal(cli_env, entry=('lab', 'watch'))
    try:
        assert 'lab prompt' in terminal.read().lower()
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    assert table_snapshot(cli_env) == before


def test_skipped_batch_case_corrected_in_feed_and_undo(cli_env: CliEnv) -> None:
    seed(cli_env)
    with db.connect(cli_env.url) as conn:
        prompt = practice_prompts.baseline(conn)
        conn.execute(
            'insert into practice_predictions (case_id,fingerprint,model,prompt_id,probability_allow,result,latency_ms) '
            "values ('case-0','fingerprint-0','',%s,0.9,'allow',1)",
            (prompt,),
        )
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b's', 'synthetic-1')
        terminal.step(b's', 'synthetic-2')
        terminal.step(b'4', 'Feed')
        terminal.step(b'p')
        terminal.step(b'1', 'synthetic-2')
        terminal.step(b'x', 'Compared 1', 'Unwanted allows 1')
        terminal.step(b'\x1b')
        with db.connect(cli_env.url) as conn:
            state = conn.execute('select case_ids, position, skipped from practice_tag_state').fetchone()
            assert state is not None and state[1:] == (2, ['case-1'])
        terminal.step(b'u')
        with db.connect(cli_env.url) as conn:
            state = conn.execute('select position, skipped from practice_tag_state').fetchone()
            assert state is not None and state[0] == 2 and set(state[1]) == {'case-0', 'case-1'}
        terminal.step(b'4', 'Feed')
        terminal.step(b'p')
        terminal.step(b'1', 'synthetic-2')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    resumed = checked_terminal(cli_env, '--resume')
    try:
        assert 'synthetic-2' in resumed.read()
        resumed.step(b'x', 'Compared 1', 'Unwanted allows 1')
        resumed.step(b'\x1b')
        resumed.step(b'u')
        with db.connect(cli_env.url) as conn:
            state = conn.execute('select position, skipped from practice_tag_state').fetchone()
            assert state is not None and state[0] == 2 and set(state[1]) == {'case-0', 'case-1'}
        resumed.step(b'q')
        assert resumed.process.wait(timeout=5) == 0
    finally:
        resumed.close()


def test_feed_review_correction_syncs_before_return(cli_env: CliEnv) -> None:
    seed(cli_env)
    with db.connect(cli_env.url) as conn:
        prompt = practice_prompts.baseline(conn)
        conn.execute(
            'insert into practice_predictions (case_id,fingerprint,model,prompt_id,probability_allow,result,latency_ms) '
            "values ('case-0','fingerprint-0','',%s,0.9,'allow',1)",
            (prompt,),
        )
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'4', 'Feed')
        terminal.step(b'\n', 'synthetic-0')
        terminal.step(b'p')
        terminal.step(b'1', 'synthetic-0')
        terminal.step(b'x', 'Compared 1', 'Unwanted allows 1')
        terminal.step(b'\x1b')
        terminal.step(b'a', 'synthetic-1')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [('case-0', 'ask'), ('case-0', 'allow')]
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


@pytest.mark.parametrize('route', ['sources', 'menu'])
def test_feed_review_return_paths_keep_batch_revision(cli_env: CliEnv, route: str) -> None:
    seed(cli_env)
    terminal = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'4', 'Feed')
        terminal.step(b'\n', 'synthetic-0')
        terminal.step(b'p')
        if route == 'sources':
            terminal.step(b'2', 'Sources')
            terminal.step(b'1', 'synthetic-0')
        else:
            terminal.step(b'v', 'Menu')
            terminal.step(b'\n', 'synthetic-0')
        terminal.step(b'a', 'synthetic-1')
        assert [(row[0], row[2]) for row in tags(cli_env)] == [('case-0', 'ask'), ('case-0', 'allow')]
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()


def test_watch_correction_preserves_saved_batch_cursor(cli_env: CliEnv) -> None:
    seed(cli_env)
    starter = checked_terminal(cli_env, '--limit', '5')
    try:
        assert 'synthetic-0' in starter.read()
        starter.step(b's', 'synthetic-1')
        starter.step(b'q')
        assert starter.process.wait(timeout=5) == 0
    finally:
        starter.close()
    with db.connect(cli_env.url) as conn:
        before = conn.execute('select batch_id, case_ids, position from practice_tag_state').fetchone()
    watch = checked_terminal(cli_env, entry=('lab', 'watch'))
    try:
        assert 'synthetic-0' in watch.read()
        watch.step(b'p')
        watch.step(b'q')
        assert watch.process.wait(timeout=5) == 0
    finally:
        watch.close()
    with db.connect(cli_env.url) as conn:
        after = conn.execute('select batch_id, case_ids, position, skipped from practice_tag_state').fetchone()
    assert after is not None and before == after[:3] and after[3] == []
