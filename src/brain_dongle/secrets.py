"""The secrets file: TOML with the Slack tokens and the serve token. Nothing here prints or raises with a token value."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from brain_dongle.config import Config

KEYS = ('slack_bot_token', 'slack_app_token', 'serve_token')


class SecretsError(Exception):
    """The secrets file could not be used. The message is safe to print: it never holds a value."""


@dataclass(frozen=True)
class Secrets:
    slack_bot_token: str | None = field(default=None, repr=False)
    slack_app_token: str | None = field(default=None, repr=False)
    serve_token: str | None = field(default=None, repr=False)


def _path(cfg: Config) -> Path | None:
    if cfg.secrets_credential is None:
        return cfg.secrets_file
    directory = os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:
        raise SecretsError('secrets credential unavailable: CREDENTIALS_DIRECTORY is not set')
    return Path(directory) / cfg.secrets_credential


def load(cfg: Config) -> Secrets:
    path = _path(cfg)
    if path is None:
        return Secrets()
    try:
        with open(path, 'rb') as f:
            data = tomllib.load(f)
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        raise SecretsError('secrets file is not valid TOML') from None
    except OSError:
        raise SecretsError('secrets file missing or unreadable') from None
    for key, value in data.items():
        if key not in KEYS:
            raise SecretsError(f'unknown key in secrets file: {key}')
        if type(value) is not str or not value:
            raise SecretsError(f'secrets key {key} must be a non-empty string')
    return Secrets(
        slack_bot_token=data.get('slack_bot_token'),
        slack_app_token=data.get('slack_app_token'),
        serve_token=data.get('serve_token'),
    )
