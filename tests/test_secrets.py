from pathlib import Path

import pytest

from brain_dongle.config import Config
from brain_dongle.secrets import SecretsError, load

BOT = 'xoxb-synthetic'
APP = 'xapp-synthetic'


def write(tmp_path: Path, data: bytes | str) -> Config:
    path = tmp_path / 'secrets.toml'
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return Config(secrets_file=path)


def test_loads_both_tokens(tmp_path: Path) -> None:
    s = load(write(tmp_path, f'slack_bot_token = "{BOT}"\nslack_app_token = "{APP}"\n'))
    assert (s.slack_bot_token, s.slack_app_token) == (BOT, APP)


def test_no_file_configured_gives_none() -> None:
    s = load(Config())
    assert s.slack_bot_token is None and s.slack_app_token is None


def test_repr_hides_tokens(tmp_path: Path) -> None:
    s = load(write(tmp_path, f'slack_bot_token = "{BOT}"\nslack_app_token = "{APP}"\n'))
    assert BOT not in repr(s) and APP not in repr(s)


def test_credential_reads_from_credentials_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / 'secrets').write_text(f'slack_bot_token = "{BOT}"\n')
    monkeypatch.setenv('CREDENTIALS_DIRECTORY', str(tmp_path))
    assert load(Config(secrets_credential='secrets')).slack_bot_token == BOT


def test_credential_without_directory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv('CREDENTIALS_DIRECTORY', raising=False)
    with pytest.raises(SecretsError, match='secrets credential unavailable: CREDENTIALS_DIRECTORY is not set'):
        load(Config(secrets_credential='secrets'))


def test_unknown_key(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='bogus') as exc:
        load(write(tmp_path, f'bogus = "{BOT}"\n'))
    assert BOT not in str(exc.value)


def test_non_string_value(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='slack_bot_token') as exc:
        load(write(tmp_path, 'slack_bot_token = 12345\n'))
    assert '12345' not in str(exc.value)


def test_empty_string(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='slack_app_token'):
        load(write(tmp_path, 'slack_app_token = ""\n'))


def test_invalid_toml(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='secrets file is not valid TOML') as exc:
        load(write(tmp_path, f'slack_bot_token = "{BOT}\n'))
    assert BOT not in str(exc.value)


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='secrets file missing or unreadable'):
        load(Config(secrets_file=tmp_path / 'nope.toml'))


def test_non_utf8_file(tmp_path: Path) -> None:
    with pytest.raises(SecretsError, match='secrets file is not valid TOML'):
        load(write(tmp_path, b'\xff\xfe'))


def test_loads_serve_token(tmp_path: Path) -> None:
    s = load(write(tmp_path, 'serve_token = "test-token"\n'))
    assert s.serve_token == 'test-token'
    assert 'test-token' not in repr(s)


def test_serve_token_defaults_none() -> None:
    assert load(Config()).serve_token is None


@pytest.mark.parametrize('text', ['serve_token = ""', 'serve_token = 5'])
def test_bad_serve_token_message_names_the_key_only(tmp_path: Path, text: str) -> None:
    with pytest.raises(SecretsError, match='serve_token'):
        load(write(tmp_path, text + '\n'))


def test_serve_token_value_never_in_unknown_key_errors(tmp_path: Path) -> None:
    with pytest.raises(SecretsError) as exc:
        load(write(tmp_path, 'serve_token = "test-token"\nbogus = "x"\n'))
    assert 'test-token' not in str(exc.value)
