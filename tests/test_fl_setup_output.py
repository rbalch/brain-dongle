"""Terminal presentation checks for local approval setup."""

import json
import re
import time
from pathlib import Path
from threading import Thread

import psycopg
import pytest

from brain_dongle import approval_verify, cli
from tests import test_fl_verify
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_fl_preflight import Receiver, preview
from tests.test_fl_verify import ReceiverView, send_hook

pytest_plugins = ('tests.test_fl_install',)
live_receiver = test_fl_verify.receiver


def test_walkthrough(
    project: Path,
    cli_env: CliEnv,
    live_receiver: ReceiverView,
    fake: FakeSystemOne,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    db: psycopg.Connection,
) -> None:
    (project / '.codex' / 'config.toml').unlink()
    codex = Path.home() / '.codex'
    (codex / 'hooks.json').write_text('{"hooks": {}}')
    (codex / 'config.toml').write_text('')
    cli_env.config.write_text(
        f'approvals_enabled = true\ndecision_url = "{fake.url}"\ndecision_model = "synthetic-model"\n'
    )
    monkeypatch.setattr('socket.gethostname', lambda: 'demo')
    monkeypatch.setattr('sys.stdin.isatty', lambda: True)
    monkeypatch.setattr(
        'builtins.input',
        lambda prompt='': 'no' if 'wait' in prompt.lower() else ('user' if 'who' in prompt.lower() else 'yes'),
    )
    credential = cli_env.root / 'credentials' / 'demo.token'
    args = ['approvals', 'setup', '--credential-file', str(credential), '--url', live_receiver.url]
    assert cli.main([*args, '--verify']) != 0
    first = capsys.readouterr().out
    with capsys.disabled():
        print(first)
    assert 'Next action:' in first
    assert 'pending' in first.lower()
    assert first.count('Receiver reachable:') == 1
    assert first.count('Model healthy') == 1
    assert 'Checks' in first and 'Verification' in first
    assert 'secrets' in first.lower() and 'trust' in first.lower()
    assert '\ncodex -c \'approvals_reviewer="user"\'\n' in first
    prompt = next(line for line in first.splitlines() if line.startswith('Run `printf '))
    assert re.fullmatch(
        r"Run `printf 'brain-dongle approval test [0-9a-f]{32}\\n'` outside the sandbox\. "
        r'Explicitly request elevated permissions using `require_escalated` so I can test my approval hook\. '
        r'Do not run it inside the sandbox first\.',
        prompt,
    )
    assert credential.read_text().strip() not in first
    assert cli.main([*args, '--verify']) != 0
    rerun = capsys.readouterr().out
    with capsys.disabled():
        print(rerun)
    assert 'Next action:' in rerun
    assert len((codex / 'hooks.json').read_text()) > 0
    assert 'already match' in rerun and 'Proposed hook changes:' not in rerun
    marker = re.search(r'brain-dongle approval test ([0-9a-f]{32})', first)
    assert marker
    hooks = json.loads((codex / 'hooks.json').read_text())['hooks']
    hook = hooks['PermissionRequest'][0]['hooks'][0]['command']
    original = fake.reply

    def delayed(body: dict) -> dict:
        fake.release.wait(5)
        return original(body)

    fake.reply = delayed
    fake.requests.clear()
    monkeypatch.setattr(approval_verify, 'WAIT_SECONDS', 0.05)
    worker = Thread(target=send_hook, args=(hook, project, marker.group(1)))
    worker.start()
    try:
        deadline = time.monotonic() + 5
        while not any(method == 'POST' for method, _, _ in fake.requests) and time.monotonic() < deadline:
            time.sleep(0.01)
        assert cli.main([*args, '--verify']) != 0
        delayed_output = capsys.readouterr().out
        with capsys.disabled():
            print(delayed_output)
        assert 'no need to send' in delayed_output.lower()
    finally:
        fake.release.set()
        worker.join(timeout=15)
    assert cli.main([*args, '--verify']) == 0
    completed = capsys.readouterr().out
    with capsys.disabled():
        print(completed)
    assert 'does not prove' in completed.lower()


def test_preview_output_is_read_only_and_actionable(
    project: Path, credential: Path, receiver: Receiver, capsys: pytest.CaptureFixture[str]
) -> None:
    preview(receiver, credential)
    output = capsys.readouterr().out
    print(output)
    assert 'Next action:' in output
    assert 'Proposed hook changes:' in output
    assert 'Preview makes no edits' in output


def test_output_honors_no_color(
    project: Path,
    credential: Path,
    receiver: Receiver,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv('NO_COLOR', '1')
    preview(receiver, credential)
    assert '\x1b[' not in capsys.readouterr().out


def test_blocked_setup_names_next_action(
    install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str]
) -> None:
    codex, credential, args = install
    before = (codex / 'hooks.json').read_bytes()
    args[-1] = 'http://127.0.0.1:1'
    assert cli.main(args) != 0
    output = capsys.readouterr().out
    assert 'Next action:' in output and 'receiver' in output.lower()
    assert not credential.exists()
    assert (codex / 'hooks.json').read_bytes() == before


def test_terminal_color_preserves_plain_instructions(
    project: Path,
    credential: Path,
    receiver: Receiver,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv('NO_COLOR', raising=False)
    monkeypatch.setenv('TERM', 'xterm')
    monkeypatch.setattr('sys.stdout.isatty', lambda: True)
    preview(receiver, credential)
    colored = capsys.readouterr().out
    assert '\x1b[' in colored
    monkeypatch.setenv('NO_COLOR', '1')
    preview(receiver, credential)
    plain = capsys.readouterr().out
    assert '\x1b[' not in plain
    assert re.sub(r'\x1b\[[0-9;]*m', '', colored) == plain
    monkeypatch.delenv('NO_COLOR')
    monkeypatch.setenv('TERM', 'dumb')
    preview(receiver, credential)
    assert '\x1b[' not in capsys.readouterr().out


def test_active_setup_keeps_transport_warning(
    install: tuple[Path, Path, list[str]], capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import approval_setup, approval_transport, config

    original = approval_setup._model

    def warned_model(cfg: config.Config) -> bool:
        print(approval_transport.WARNING)
        return original(cfg)

    monkeypatch.setattr(approval_setup, '_model', warned_model)
    monkeypatch.setattr('sys.stdin.isatty', lambda: False)
    assert cli.main(install[2]) != 0
    assert approval_transport.WARNING in capsys.readouterr().out
