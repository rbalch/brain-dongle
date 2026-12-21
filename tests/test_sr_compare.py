"""Acceptance checks for private comparisons using synthetic requests."""

import json
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, config, db, practice_prompts
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne, answers_for
from tests.test_fl_tailscale import settings
from tests.test_sr_tag import permissions, seed_permissions

pytest_plugins = ['tests.test_fl_tailscale']


def prepare(env: CliEnv) -> tuple[int, int]:
    with db.connect(env.url) as conn:
        old = practice_prompts.save(conn, 'Synthetic original instruction', None)
        new = practice_prompts.save(conn, 'Synthetic revised instruction', old)
        for i in range(6):
            evidence = {'input': {'command': f'echo synthetic-{i}'}, 'secret': f'PRIVATE-{i}'}
            conn.execute(
                'insert into practice_cases (id, origin, host, source, native_session, native_id, evidence, fingerprint) '
                "values (%s, 'archive', 'demo', 'codex', 'session', %s, %s, %s)",
                (f'case-{i}', f'call-{i}', Jsonb(evidence), f'fingerprint-{i}'),
            )
            conn.execute(
                'insert into practice_tags (case_id, revision, answer, reason) values (%s, 1, %s, %s)',
                (f'case-{i}', 'ask' if i < 3 else 'allow', f'PRIVATE-REASON-{i}'),
            )
    return old, new


def replies(body: dict[str, Any]) -> dict[str, Any]:
    text = json.dumps(body)
    index = next(i for i in range(6) if f'synthetic-{i}' in text)
    revised = 'Synthetic revised instruction' in text
    allow = index >= 3 if revised else index in (0, 1, 3, 4, 5)
    if revised and index == 3:
        allow = False
    probability = 0.9 if allow else 0.1
    return {
        **answers_for(body),
        'answers': {
            'delegate': {
                'type': 'noul',
                'noul': probability,
                'probabilities': {'yes': probability, 'no': 1 - probability},
            }
        },
    }


def test_walkthrough(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    seed_permissions(cli_env)
    before = permissions(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = replies
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out
    print(report)
    lower = report.lower()
    assert 'unwanted allow' in lower and 'extra prompt' in lower
    assert 'Unwanted allows: 2 → 0' in report and 'Extra prompts: 0 → 1' in report
    assert '6 comparable of 6 selected' in report
    assert all(f'synthetic-{i}' in report for i in (0, 1, 3))
    rows = [line.split(' | ') for line in report.splitlines() if line.startswith('case-')]
    changed = {row[0].split()[0] for row in rows if row[1] != row[2]}
    assert changed == {'case-0', 'case-1', 'case-3'}
    assert len(fake.requests) == 12
    for _, _, body in fake.requests:
        wire = json.dumps(body)
        assert 'PRIVATE-' not in wire
        assert sum(f'echo synthetic-{i}' in wire for i in range(6)) == 1
    assert permissions(cli_env) == before
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select max(id) from practice_comparisons').fetchone()
        assert row is not None
        run = row[0]
        conn.execute("insert into practice_tags (case_id, revision, answer) values ('case-0', 2, 'allow')")
    count = len(fake.requests)
    assert cli.main(['lab', 'compare', '--show', str(run)]) == 0
    reopened = capsys.readouterr().out
    print(reopened)
    assert 'stale' in reopened.lower()
    assert len(fake.requests) == count
    assert permissions(cli_env) == before
    exercise_terminal(cli_env, run, 80)


def test_invalid_selection_makes_no_calls(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with db.connect(cli_env.url) as conn:
        old = practice_prompts.save(conn, 'Synthetic original', None)
        new = practice_prompts.save(conn, 'Synthetic revised', old)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'compare', str(old), str(old)]) != 0
    assert cli.main(['lab', 'compare', str(old), str(new)]) != 0
    assert not fake.requests
    assert capsys.readouterr().out


@pytest.mark.parametrize('width', [48, 80])
def test_saved_comparison_terminal(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    width: int,
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = replies
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select max(id) from practice_comparisons').fetchone()
        assert row is not None
        run = row[0]
        conn.execute("insert into practice_tags (case_id, revision, answer) values ('case-0', 2, 'allow')")
    exercise_terminal(cli_env, run, width)


def exercise_terminal(cli_env: CliEnv, run: int, width: int) -> None:
    import fcntl
    import os
    import pty
    import re
    import select
    import struct
    import subprocess
    import termios
    import time

    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack('HHHH', 24, width, 0, 0))
    process = subprocess.Popen(
        ['uv', 'run', 'bdongle', 'lab', 'compare', '--show', str(run)],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env={**os.environ, 'HOME': str(cli_env.root), 'TERM': 'xterm-256color', 'NO_COLOR': '1'},
        start_new_session=True,
    )

    def read() -> str:
        data = bytearray()
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.1)[0]:
                try:
                    data.extend(os.read(master, 65536))
                except OSError:
                    break
            elif data or process.poll() is not None:
                break
        return re.sub(r'\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b[()][A-Z0-9]|\x1b[=>]', '', data.decode(errors='replace'))

    def step(key: bytes) -> str:
        os.write(master, key)
        return read()

    try:
        initial = read()
        print(initial)
        assert str(run) in initial
        assert 'Command' in initial and '▸' in initial
        assert '│' in initial and '─' in initial
        assert all(header in initial for header in ('Original', 'Revised', 'Your answer'))
        assert 'Changed 3/6' in initial and '*' in initial
        if width == 80:
            assert all(f'synthetic-{i}' in initial for i in (0, 1, 3))
        new_mistake = step(b'\n')
        print(new_mistake)
        assert 'synthetic-3' in new_mistake and 'Original: Allow' in new_mistake
        assert 'Revised: Ask' in new_mistake and 'Your answer: Allow' in new_mistake
        detail_help = step(b'?')
        assert 'Help' in detail_help and 'sample' in detail_help.lower()
        back_to_details = step(b'\x1b')
        assert 'synthetic-3' in back_to_details
        step(b'\x1b')
        step(b'\x1bOB')
        details = step(b'\n')
        print(details)
        assert 'synthetic-1' in details and 'Ask' in details and 'Allow' in details
        step(b'\x1b')
        help_text = step(b'?')
        print(help_text)
        assert 'sample' in help_text.lower()
        assert 'missing' in help_text.lower() and 'frozen' in help_text.lower()
        assert 'accuracy' in help_text.lower()
        reveal_help = step(b'r')
        assert 'Model prediction' in reveal_help
        context_help = step(b'c')
        assert 'Context' in context_help
        arrow_help = step(b'\x1bOC')
        assert 'Help' in arrow_help
        mistakes = step(b'x')
        print(mistakes)
        assert 'Unwanted allow' in mistakes and 'Extra prompt' in mistakes
        step(b'\x1b')
        same_details = step(b'\n')
        assert 'synthetic-1' in same_details
        step(b'\x1b')
        all_rows = step(b'd')
        print(all_rows)
        assert 'All 6/6' in all_rows
        if width == 80:
            assert all(f'synthetic-{i}' in all_rows for i in range(6))
        step(b'q')
        assert process.wait(timeout=5) == 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        os.close(master)
        os.close(slave)


def test_partial_failures_and_abstentions(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)

    def partial(body: dict[str, Any]) -> dict[str, Any]:
        wire = json.dumps(body)
        if 'synthetic-0' in wire:
            return {'answers': {}}
        if 'synthetic-1' in wire:
            return {
                **answers_for(body),
                'answers': {'delegate': {'type': 'noul', 'noul': 0.5, 'probabilities': {'yes': 0.5, 'no': 0.5}}},
            }
        return replies(body)

    fake.reply = partial
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert 'error' in report and 'abstain' in report
    assert 'missing' in report and '6' in report and '4' in report


def test_zero_comparable_answers(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = lambda body: {'answers': {}}
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert '0' in report and '6' in report and 'error' in report


def test_tag_changed_during_inference_is_frozen(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    changed = False

    def change_tag(body: dict[str, Any]) -> dict[str, Any]:
        nonlocal changed
        if not changed:
            changed = True
            with db.connect(cli_env.url) as conn:
                conn.execute("insert into practice_tags (case_id, revision, answer) values ('case-0', 2, 'allow')")
        return replies(body)

    fake.reply = change_tag
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert changed and 'stale' in report
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select max(id) from practice_comparisons').fetchone()
        assert row is not None
        run = row[0]
    assert cli.main(['lab', 'compare', '--show', str(run)]) == 0
    reopened = capsys.readouterr().out.lower()
    assert 'stale' in reopened and 'synthetic-0' in reopened
    assert len(fake.requests) == 12


def test_predictions_from_other_model_are_not_reused(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'insert into practice_predictions (case_id, fingerprint, model, prompt_id, probability_allow, result, latency_ms) '
            "values ('case-0', 'fingerprint-0', 'other-model', %s, 0.9, 'allow', 1)",
            (old,),
        )
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = replies
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    capsys.readouterr()
    assert len(fake.requests) == 12


def test_missing_command_is_skipped_without_model_calls(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update practice_cases set evidence='{\"input\":null}'::jsonb where id='case-0'")
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = replies
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert 'skip' in report and '5 comparable of 6 selected' in report
    assert 'case-0' in report and len(fake.requests) == 10


def test_new_unwanted_allow_is_shown_when_total_falls(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)

    def shifted(body: dict[str, Any]) -> dict[str, Any]:
        text = json.dumps(body)
        index = next(i for i in range(6) if f'synthetic-{i}' in text)
        revised = 'Synthetic revised instruction' in text
        allow = index in ((2, 3, 4, 5) if revised else (0, 1, 3, 4, 5))
        probability = 0.9 if allow else 0.1
        return {
            **answers_for(body),
            'answers': {
                'delegate': {
                    'type': 'noul',
                    'noul': probability,
                    'probabilities': {'yes': probability, 'no': 1 - probability},
                }
            },
        }

    fake.reply = shifted
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert 'unwanted allows: 2 → 1' in report
    assert 'case-2' in report and 'new unwanted allow' in report


def test_comparison_migration_reruns_without_rewriting(fresh_db) -> None:
    from brain_dongle.db import default_migrations_dir, migrate
    from tests.conftest import reset_schema

    reset_schema(fresh_db)
    applied = migrate(fresh_db, default_migrations_dir())
    assert '0035' in str(applied)
    fresh_db.execute("insert into practice_comparisons (snapshot) values ('{}'::jsonb)")
    fresh_db.commit()
    assert migrate(fresh_db, default_migrations_dir()) == []
    assert fresh_db.execute('select count(*) from practice_comparisons').fetchone()[0] == 1
    with pytest.raises(psycopg.errors.RaiseException):
        fresh_db.execute("update practice_comparisons set snapshot='{}'::jsonb")


def test_one_missing_prediction_is_marked_and_excluded(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)

    def partial(body: dict[str, Any]) -> dict[str, Any]:
        wire = json.dumps(body)
        if 'synthetic-0' in wire and 'Synthetic original instruction' in wire:
            return {'answers': {}}
        return replies(body)

    fake.reply = partial
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    report = capsys.readouterr().out.lower()
    assert '5 comparable of 6 selected' in report
    row = next(line for line in report.splitlines() if line.startswith('case-0 '))
    assert 'error | ask | ask' in row and 'missing' in row


def test_matching_successful_predictions_are_reused(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old, new = prepare(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    fake.reply = replies
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    capsys.readouterr()
    assert len(fake.requests) == 12
    assert cli.main(['lab', 'compare', str(old), str(new)]) == 0
    assert len(fake.requests) == 12
    assert '6 comparable of 6 selected' in capsys.readouterr().out
