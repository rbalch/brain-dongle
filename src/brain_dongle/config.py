"""Config: TOML at $BDONGLE_CONFIG (default /etc/bdongle/config.toml). A missing file means defaults."""

import os
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

DEFAULT_PATH = Path('/etc/bdongle/config.toml')


@dataclass(frozen=True)
class HostConfig:
    max_silent_nights: int = 1
    pull: str | None = None


@dataclass(frozen=True)
class Config:
    database_url: str = 'postgresql:///braindongle'
    inbox: Path = Path('/var/lib/braindongle/inbox')
    archive: Path = Path('/var/lib/braindongle/archive')
    slack_webhook_file: Path | None = None
    slack_webhook_credential: str | None = None
    slack_channel: str | None = None
    secrets_file: Path | None = None
    secrets_credential: str | None = None
    hosts: dict[str, HostConfig] = field(default_factory=dict)


def _reject_unknown(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ValueError(f'unknown config key(s) in {where}: {", ".join(unknown)}')


def _string(table: dict[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if type(value) is not str:
        raise ValueError(f'config key {key} must be a string, got {value!r}')
    return value


SLACK_CHANNEL = re.compile(r'[CG][A-Z0-9]{8,}')
CREDENTIAL_NAME = re.compile(r'[A-Za-z0-9_-]+')
PULL_SSH = re.compile(r'^ssh://(?:[^@/:\s]+@)?(?P<host>[^@/:\s-][^@/:\s]*)(?::(?P<port>\d+))?/?$')


def _pull(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is str and value == 'local':
        return value
    match = PULL_SSH.match(value) if type(value) is str else None
    if match is None or (match['port'] is not None and not 1 <= int(match['port']) <= 65535):
        raise ValueError(f'pull in [hosts.{name}] must be "local" or ssh://[user@]host[:port], got {value!r}')
    return value


def _host(name: str, table: Any) -> HostConfig:
    if not isinstance(table, dict):
        raise TypeError(f'[hosts.{name}] must be a table')
    _reject_unknown(table, {'max_silent_nights', 'pull'}, f'[hosts.{name}]')
    nights = table.get('max_silent_nights', 1)
    if type(nights) is not int:  # an exact check: bool is an int subclass and must not pass
        raise ValueError(f'max_silent_nights in [hosts.{name}] must be an integer, got {nights!r}')
    return HostConfig(max_silent_nights=nights, pull=_pull(name, table.get('pull')))


def load(path: Path | None = None) -> Config:
    if path is None:
        path = Path(os.environ.get('BDONGLE_CONFIG', str(DEFAULT_PATH)))
    data: dict[str, Any] = {}
    if path.exists():
        with path.open('rb') as f:
            data = tomllib.load(f)
    _reject_unknown(
        data,
        {
            'database_url',
            'inbox',
            'archive',
            'slack_webhook_file',
            'slack_webhook_credential',
            'slack_channel',
            'secrets_file',
            'secrets_credential',
            'hosts',
        },
        'top level',
    )
    defaults = Config()
    hosts = data.get('hosts', {})
    if not isinstance(hosts, dict):
        raise TypeError('hosts must be a table')
    webhook = _string(data, 'slack_webhook_file', '')
    credential = _string(data, 'slack_webhook_credential', '')
    if webhook and credential:
        raise ValueError('set only one of slack_webhook_file and slack_webhook_credential, not both')
    channel = _string(data, 'slack_channel', '')
    if channel and not SLACK_CHANNEL.fullmatch(channel):
        raise ValueError(f'config key slack_channel must be a Slack channel ID like C0123456789, got {channel!r}')
    secrets_file = _string(data, 'secrets_file', '')
    secrets_credential = _string(data, 'secrets_credential', '')
    if secrets_credential and not CREDENTIAL_NAME.fullmatch(secrets_credential):
        raise ValueError('config key secrets_credential must match [A-Za-z0-9_-]+')
    if secrets_file and secrets_credential:
        raise ValueError('set only one of secrets_file and secrets_credential, not both')
    database_url = _string(data, 'database_url', defaults.database_url)
    return Config(
        database_url=os.environ.get('BDONGLE_DATABASE_URL') or database_url,
        inbox=Path(_string(data, 'inbox', str(defaults.inbox))),
        archive=Path(_string(data, 'archive', str(defaults.archive))),
        slack_webhook_file=Path(webhook) if webhook else None,
        slack_webhook_credential=credential or None,
        slack_channel=channel or None,
        secrets_file=Path(secrets_file) if secrets_file else None,
        secrets_credential=secrets_credential or None,
        hosts={name: _host(name, table) for name, table in hosts.items()},
    )
