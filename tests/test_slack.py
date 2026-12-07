import socket
from collections.abc import Iterator
from pathlib import Path

import pytest

from brain_dongle import cli
from brain_dongle.slack import SlackError, client, post, whoami
from tests.fakeslack import FakeSlack

TOKEN = 'xoxb-synthetic'
CHANNEL = 'CFAKE00001'


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    (tmp_path / 'secrets.toml').write_text(f'slack_bot_token = "{TOKEN}"\n')
    config = tmp_path / 'config.toml'
    config.write_text(f'slack_channel = "{CHANNEL}"\nsecrets_file = "{tmp_path}/secrets.toml"\n')
    monkeypatch.setenv('BDONGLE_CONFIG', str(config))
    return tmp_path


@pytest.fixture
def fake(env: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeSlack]:
    f = FakeSlack()
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    yield f
    f.close()


def test_check(fake: FakeSlack, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['slack', 'check']) == 0
    assert capsys.readouterr().out == f'bot brain-dongle (UFAKEBOT01) in Fake Team; channel {CHANNEL}\n'
    method, _, auth = fake.calls[0]
    assert method == 'auth.test' and auth == f'Bearer {TOKEN}'


def test_post(fake: FakeSlack, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['slack', 'check', '--post', 'hello']) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1] == f'posted to {CHANNEL} at 1700000000.000100'
    method, fields, _ = fake.calls[1]
    assert method == 'chat.postMessage'
    assert fields['channel'] == CHANNEL and fields['text'] == 'hello'


def test_api_error(env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    f = FakeSlack(error='invalid_auth')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    assert cli.main(['slack', 'check']) == 1
    f.close()
    captured = capsys.readouterr()
    assert captured.err == 'bdongle slack: invalid_auth\n'
    assert TOKEN not in captured.out + captured.err


def test_non_json_reply(env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    f = FakeSlack(raw=b'<html>bad gateway\nline2</html>', status=502)
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    assert cli.main(['slack', 'check']) == 1
    f.close()
    captured = capsys.readouterr()
    assert captured.err == 'bdongle slack: SlackApiError\n'
    assert 'bad gateway' not in captured.out + captured.err


def test_429_without_error(env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    f = FakeSlack(raw=b'{}', status=429)
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    assert cli.main(['slack', 'check']) == 1
    f.close()
    assert capsys.readouterr().err == 'bdongle slack: SlackApiError\n'


def test_url_without_trailing_slash(
    fake: FakeSlack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', fake.url.rstrip('/'))
    assert cli.main(['slack', 'check']) == 0
    assert 'bot brain-dongle' in capsys.readouterr().out


def test_bare_slack_prints_group_usage(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(['slack']) == 2
    out = capsys.readouterr().out
    assert 'usage: bdongle slack' in out and 'check' in out


def test_refused_connection(env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        monkeypatch.setenv('BDONGLE_SLACK_API_URL', f'http://127.0.0.1:{port}/api/')
        assert cli.main(['slack', 'check']) == 1
    captured = capsys.readouterr()
    assert captured.err.startswith('bdongle slack: ') and captured.err.count('\n') == 1
    assert 'Error' in captured.err
    assert TOKEN not in captured.out + captured.err


def test_no_secrets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    config = tmp_path / 'config.toml'
    config.write_text(f'slack_channel = "{CHANNEL}"\n')
    monkeypatch.setenv('BDONGLE_CONFIG', str(config))
    assert cli.main(['slack', 'check']) == 1
    assert capsys.readouterr().err == 'bdongle slack: no slack_bot_token in secrets\n'


def test_no_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / 'secrets.toml').write_text(f'slack_bot_token = "{TOKEN}"\n')
    config = tmp_path / 'config.toml'
    config.write_text(f'secrets_file = "{tmp_path}/secrets.toml"\n')
    monkeypatch.setenv('BDONGLE_CONFIG', str(config))
    assert cli.main(['slack', 'check']) == 1
    assert capsys.readouterr().err == 'bdongle slack: no slack_channel configured\n'


def test_credential_directory(
    tmp_path: Path, fake: FakeSlack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cred = tmp_path / 'creds'
    cred.mkdir()
    (cred / 'secrets').write_text(f'slack_bot_token = "{TOKEN}"\n')
    config = tmp_path / 'cred.toml'
    config.write_text(f'slack_channel = "{CHANNEL}"\nsecrets_credential = "secrets"\n')
    monkeypatch.setenv('BDONGLE_CONFIG', str(config))
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(cred))
    assert cli.main(['slack', 'check']) == 0
    monkeypatch.delenv('CREDENTIALS_DIRECTORY')
    capsys.readouterr()
    assert cli.main(['slack', 'check']) == 1
    assert 'CREDENTIALS_DIRECTORY is not set' in capsys.readouterr().err


def test_client_functions(fake: FakeSlack) -> None:
    c = client(TOKEN)
    ident = whoami(c)
    assert (ident.user, ident.user_id, ident.team) == ('brain-dongle', 'UFAKEBOT01', 'Fake Team')
    assert post(c, CHANNEL, 'hi') == '1700000000.000100'


def test_client_error_is_slack_error(env: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    f = FakeSlack(error='ratelimited')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    with pytest.raises(SlackError, match='ratelimited'):
        whoami(client(TOKEN))
    f.close()


@pytest.mark.parametrize(
    ('raw', 'err'),
    [
        (b'{"ok":true}', 'bdongle slack: malformed Slack reply\n'),
        (b'[1]', 'bdongle slack: AttributeError\n'),
    ],
)
def test_bad_reply_shapes(
    env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], raw: bytes, err: str
) -> None:
    f = FakeSlack(raw=raw)
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    assert cli.main(['slack', 'check']) == 1
    f.close()
    captured = capsys.readouterr()
    assert captured.err == err
    assert captured.out == ''


def test_post_reply_missing_ts(env: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    f = FakeSlack(raw=b'{"ok":true}')
    monkeypatch.setenv('BDONGLE_SLACK_API_URL', f.url)
    with pytest.raises(SlackError, match='malformed Slack reply'):
        post(client(TOKEN), CHANNEL, 'hi')
    f.close()
