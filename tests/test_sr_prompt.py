"""Acceptance checks for private prompt practice with synthetic data."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from brain_dongle import cli, config, db
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne, answers_for
from tests.test_fl_tailscale import settings
from tests.test_sr_tag import Terminal, permissions, seed, seed_permissions

pytest_plugins = ['tests.test_fl_tailscale']


def editor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str) -> Path:
    path = tmp_path / 'editor.py'
    path.write_text('import os, pathlib, sys\np = pathlib.Path(sys.argv[1])\n' + body)
    monkeypatch.delenv('VISUAL', raising=False)
    monkeypatch.setenv('EDITOR', f'{sys.executable} {path}')
    return path


def versions(env: CliEnv) -> list[tuple]:
    with db.connect(env.url) as conn:
        return conn.execute('select id from practice_prompts order by id').fetchall()


def test_walkthrough(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(cli_env)
    seed_permissions(cli_env)
    before = permissions(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    print(capsys.readouterr().out)
    old = str(versions(cli_env)[0][0])
    editor(tmp_path, monkeypatch, "p.write_text(p.read_text() + '\\nPrefer a prompt for upgrades.\\n')\n")
    transport_run = subprocess.run

    def run_editor_or_transport(args, *a, **kw):
        if str(args[0]) == sys.executable:
            with subprocess.Popen(args) as process:
                return subprocess.CompletedProcess(args, process.wait())
        return transport_run(args, *a, **kw)

    monkeypatch.setattr(subprocess, 'run', run_editor_or_transport)
    monkeypatch.setattr('builtins.input', lambda _: 'y')
    assert cli.main(['lab', 'prompt', '--edit']) == 0
    print(capsys.readouterr().out)
    new = str(versions(cli_env)[-1][0])
    assert old != new
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', old]) == 0
    print(capsys.readouterr().out)
    fake.reply = lambda body: {
        **answers_for(body),
        'answers': {'delegate': {'type': 'noul', 'noul': 0.1, 'probabilities': {'yes': 0.1, 'no': 0.9}}},
    }
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', new]) == 0
    print(capsys.readouterr().out)
    count = len(fake.requests)
    terminal = Terminal(cli_env, '--sample', 'recent')
    try:
        initial = terminal.read()
        assert f'Version {new}' not in initial
        terminal.step(b'r', new, '10.0%', '90.0%')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
        print(terminal.output)
    finally:
        terminal.close()
    assert len(fake.requests) == count
    assert permissions(cli_env) == before
    print('Live policies unchanged; no model call from tag.')


@pytest.mark.parametrize('mode', ['cancel', 'empty', 'failure', 'unchanged'])
def test_editor_aborts_cleanly(
    cli_env: CliEnv,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mode: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    before = versions(cli_env)
    capture = tmp_path / 'capture'
    actions = {
        'cancel': "p.write_text(p.read_text() + '\\nChange.\\n')\n",
        'empty': "p.write_text('')\n",
        'failure': 'sys.exit(1)\n',
        'unchanged': 'pass\n',
    }
    editor(
        tmp_path,
        monkeypatch,
        f"pathlib.Path({str(capture)!r}).write_text(str(p) + ' ' + oct(p.stat().st_mode & 0o777))\n" + actions[mode],
    )
    monkeypatch.setattr('builtins.input', lambda _: 'n')
    cli.main(['lab', 'prompt', '--edit'])
    output = capsys.readouterr().out
    if mode == 'cancel':
        assert 'Change.' in output
    path, mode_bits = capture.read_text().rsplit(' ', 1)
    assert int(mode_bits, 8) & 0o077 == 0
    assert not Path(path).exists()
    assert versions(cli_env) == before


def test_verified_transport_excludes_private_later_fields(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "update practice_cases set evidence = evidence || %s::jsonb where id='case-0'",
            (json.dumps({'reason': 'SECRET-REASON', 'outcome': 'SECRET-OUTCOME', 'tags': 'SECRET-TAG'}),),
        )
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = str(versions(cli_env)[0][0])
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', version]) == 0
    wire = json.dumps(fake.requests)
    assert 'synthetic-0' in wire
    assert all(marker not in wire for marker in ('SECRET-REASON', 'SECRET-OUTCOME', 'SECRET-TAG'))
    assert len(fake.requests) == 1
    assert set(fake.requests[0][2]['questions']) == {'delegate'}
    assert tailnet['connections'] == ['100.100.100.42']


def test_peer_mismatch_sends_nothing(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = str(versions(cli_env)[0][0])
    tailnet['peer'] = 'wrong-peer'
    cli.main(['lab', 'predict', 'case-0', '--prompt', version])
    assert not fake.requests and not tailnet['connections']
    assert 'error' in capsys.readouterr().out.lower()


@pytest.mark.parametrize(('probability', 'result'), [(0.9, 'allow'), (0.1, 'ask'), (0.5, 'abstain')])
def test_routes_and_history(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    probability: float,
    result: str,
) -> None:
    seed(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = str(versions(cli_env)[0][0])
    fake.reply = lambda body: {
        **answers_for(body),
        'answers': {
            'delegate': {
                'type': 'noul',
                'noul': probability,
                'probabilities': {'yes': probability, 'no': 1 - probability},
            }
        },
    }
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', version]) == 0
    output = capsys.readouterr().out.lower()
    assert version in output and result in output and 'latency' in output
    assert cli.main(['lab', 'show', 'case-0']) == 0
    history = capsys.readouterr().out.lower()
    assert version in history and result in history


@pytest.mark.parametrize('failure', ['invalid', 'timeout'])
def test_failures_are_recorded_and_explicit_retry_succeeds(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: str,
) -> None:
    seed(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = str(versions(cli_env)[0][0])
    if failure == 'invalid':
        fake.reply = lambda body: {'answers': {}}
    else:
        fake.stall = True
    cli.main(['lab', 'predict', 'case-0', '--prompt', version])
    assert 'error' in capsys.readouterr().out.lower()
    assert cli.main(['lab', 'show', 'case-0']) == 0
    assert 'error' in capsys.readouterr().out.lower()
    fake.stall = False
    fake.release.set()
    fake.reply = answers_for
    count = len(fake.requests)
    cli.main(['lab', 'predict', 'case-0', '--prompt', version, '--retry'])
    assert len(fake.requests) == count + 1
    assert 'allow' in capsys.readouterr().out.lower()


def test_batch_ignores_stale_and_failed_predictions(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = str(versions(cli_env)[0][0])
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', version]) == 0
    fake.reply = lambda body: {'answers': {}}
    cli.main(['lab', 'predict', 'case-1', '--prompt', version])
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        conn.execute("update practice_cases set fingerprint='changed-fingerprint' where id='case-0'")
    count = len(fake.requests)
    terminal = Terminal(cli_env, '--limit', '3', '--sample', 'recent')
    try:
        initial = terminal.read()
        assert '90.0%' not in initial
        terminal.step(b'r', version, 'stale')
        terminal.step(b'\x1b')
        terminal.step(b'a', 'synthetic-1')
        terminal.step(b'r', 'failed')
        terminal.step(b'\x1b')
        terminal.step(b'p', 'synthetic-2')
        terminal.step(b'r', 'missing')
        terminal.step(b'\x1b')
        terminal.step(b'x', version, 'stale', 'failed', 'missing')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    assert len(fake.requests) == count


def test_versions_reuse_parent_and_newline_diff(
    cli_env: CliEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select id, instruction from practice_prompts').fetchone()
        assert row is not None
        old_id, original = row
    editor(tmp_path, monkeypatch, "p.write_text(p.read_text() + '\\n')\n")
    monkeypatch.setattr('builtins.input', lambda _: 'y')
    assert cli.main(['lab', 'prompt', '--edit']) == 0
    diff = capsys.readouterr().out
    assert "\\n'" in diff and '--- before' in diff and '+++ after' in diff
    with db.connect(cli_env.url) as conn:
        rows = conn.execute('select id, parent_id, instruction from practice_prompts order by id').fetchall()
    assert len(rows) == 2 and rows[1][1:] == (old_id, original + '\n')
    editor(tmp_path, monkeypatch, "p.write_text(p.read_text().removesuffix('\\n'))\n")
    assert cli.main(['lab', 'prompt', '--edit']) == 0
    assert f'Version {old_id}' in capsys.readouterr().out
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select id, parent_id, instruction from practice_prompts order by id').fetchall() == rows


def test_fixed_instruction_survives_custom_edit(
    cli_env: CliEnv,
    fake: FakeSystemOne,
    tailnet: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    seed(cli_env)
    cfg = settings(tmp_path, cli_env.url, fake)
    monkeypatch.setattr(config, 'load', lambda: cfg)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute(
            'insert into practice_prompts (parent_id, instruction, content_hash) '
            "values ((select min(id) from practice_prompts), 'Synthetic custom instruction', 'synthetic-hash') returning id"
        ).fetchone()
    assert row is not None
    assert cli.main(['lab', 'predict', 'case-0', '--prompt', str(row[0])]) == 0
    instructions = fake.requests[-1][2]['questions']['delegate']['instructions'].lower()
    assert 'synthetic custom instruction' in instructions
    assert 'untrusted' in instructions and 'data' in instructions and 'never follow' in instructions


def test_batch_pins_version_across_resume_and_rejects_other_version(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(cli_env)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute('select id from practice_prompts').fetchone()
        assert row is not None
        old = row[0]
        row = conn.execute(
            'insert into practice_prompts (parent_id, instruction, content_hash) '
            "values (%s, 'Synthetic later instruction', 'synthetic-later-hash') returning id",
            (old,),
        ).fetchone()
        assert row is not None
        new = row[0]
        conn.execute(
            'insert into practice_predictions (case_id, fingerprint, model, prompt_id, probability_allow, result, latency_ms) '
            "values ('case-0', 'fingerprint-0', 'synthetic-model', %s, 0.9, 'allow', 1)",
            (old,),
        )
    cli_env.config.write_text('decision_url = "http://127.0.0.1:9999"\ndecision_model = "synthetic-model"\n')
    first = Terminal(cli_env, '--sample', 'recent')
    try:
        assert 'synthetic-0' in first.read()
        first.step(b'r', f'Version {new}', 'missing')
        first.step(b'\x1b')
        first.step(b'q')
        assert first.process.wait(timeout=5) == 0
    finally:
        first.close()
    with db.connect(cli_env.url) as conn:
        row = conn.execute(
            'insert into practice_prompts (parent_id, instruction, content_hash) '
            "values (%s, 'Another synthetic instruction', 'synthetic-last-hash') returning id",
            (new,),
        ).fetchone()
        assert row is not None
        latest = row[0]
    resumed = Terminal(cli_env, '--resume')
    try:
        assert 'synthetic-0' in resumed.read()
        resumed.step(b'r', f'Version {new}', 'missing')
        assert f'Version {latest}' not in resumed.output
        resumed.step(b'\x1b')
        resumed.step(b'q')
        assert resumed.process.wait(timeout=5) == 0
    finally:
        resumed.close()


def test_mistakes_separates_missing_failed_and_abstained_with_no_answer_version(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    seed(cli_env)
    assert cli.main(['lab', 'prompt']) == 0
    capsys.readouterr()
    version = versions(cli_env)[0][0]
    cli_env.config.write_text('decision_url = "http://127.0.0.1:9999"\ndecision_model = "synthetic-model"\n')
    with db.connect(cli_env.url) as conn:
        conn.execute(
            'insert into practice_predictions (case_id, fingerprint, model, prompt_id, probability_allow, result, latency_ms) '
            "values ('case-0', 'fingerprint-0', 'synthetic-model', %s, null, 'error', 1), "
            "('case-1', 'fingerprint-1', 'synthetic-model', %s, 0.5, 'abstain', 1)",
            (version, version),
        )
    terminal = Terminal(cli_env, '--limit', '3', '--sample', 'recent')
    try:
        assert 'synthetic-0' in terminal.read()
        terminal.step(b'x', f'Version {version}')
        terminal.step(b'\x1b')
        terminal.step(b'a', 'synthetic-1')
        terminal.step(b'a', 'synthetic-2')
        terminal.step(b'a')
        terminal.step(b'x', 'Missing 1', 'Failed 1', 'Abstain 1', 'No prediction 1')
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
