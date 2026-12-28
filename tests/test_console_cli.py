from datetime import UTC, datetime, timedelta

import pytest

from brain_dongle import cli
from brain_dongle.console import ConsoleService
from brain_dongle.console.ssh import SSHBox
from tests.test_console_box import PIN


def write_grant(path, extra=''):
    until = (datetime.now(UTC) + timedelta(hours=2)).isoformat()
    path.write_text(f"""reads = ["check"]
interval_seconds = 60
until = {until}
once = true
{extra}
[target]
company = "demo"
host = "private-box"
host_id = "{PIN}"
user = "worker"
account = "worker-gh"
remote = "demo/test"
worktree = "/demo/test"
branch = "work"
head = "{'a' * 40}"
pr = 42
[policy]
display = "status"
retain = "status"
phone = "off"
model = false
""")
    return str(path)


def test_setup_and_poll(cli_env, db, monkeypatch, capsys):
    path = write_grant(cli_env.root / 'watch.toml')
    calls = []

    def read(self, w):
        calls.append(w['id'])
        return {'status': 'ok', 'check': 'failed', 'merged': False, 'body': 'secret'}

    monkeypatch.setattr(SSHBox, 'read', read)
    monkeypatch.setattr('builtins.input', lambda prompt: 'no')
    assert cli.main(['console', 'setup', path]) == 0
    assert not ConsoleService(db, box=None).watches() and not calls
    out = capsys.readouterr().out
    assert 'private-box' in out and 'check' in out and 'until' in out
    monkeypatch.setattr('builtins.input', lambda prompt: 'approve')
    assert cli.main(['console', 'setup', path]) == 0
    assert not calls
    assert cli.main(['console', 'poll']) == 0
    assert cli.main(['console', 'poll']) == 0
    assert len(calls) == 1
    assert cli.main(['console', 'list']) == 0
    out = capsys.readouterr().out
    assert 'private-box' in out and 'failed' in out and 'secret' not in out
    assert cli.main(['status']) == 0
    assert 'private-box' not in capsys.readouterr().out
    assert cli.main(['console', 'cancel', str(calls[0])]) == 0
    assert not ConsoleService(db, box=None).watches()


def test_unapproved_field(cli_env, capsys, monkeypatch):
    path = write_grant(cli_env.root / 'watch.toml', 'token = "sensitive"')
    monkeypatch.setattr('builtins.input', lambda prompt: pytest.fail('invalid settings'))
    assert cli.main(['console', 'setup', path]) == 1
    out = capsys.readouterr()
    assert 'sensitive' not in out.out + out.err


def test_empty_poll(cli_env, monkeypatch):
    monkeypatch.setattr(SSHBox, 'read', lambda *a: pytest.fail('unregistered access'))
    assert cli.main(['console', 'poll']) == 0
