"""Config: TOML at $BDONGLE_CONFIG (default /etc/bdongle/config.toml). A missing file means defaults."""

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from brain_dongle import cron

DEFAULT_PATH = Path('/etc/bdongle/config.toml')


SKIP_LOOKBACK = timedelta(days=14)


@dataclass(frozen=True)
class HostConfig:
    max_silent_nights: int = 1
    pull: str | None = None
    skip: tuple[cron.Cron, ...] = ()  # local times this host is not pulled or expected

    def skipped(self, when: datetime) -> cron.Cron | None:
        """The first skip pattern `when` falls in (read as local time), or None."""
        local = when.astimezone()
        return next((pattern for pattern in self.skip if pattern.matches(local)), None)

    def expected_time(self, since: datetime, until: datetime) -> timedelta:
        """Time between `since` and `until` outside every skip pattern, sampled per minute over the last 14 days.

        Anything older than 14 days counts in full: a host that quiet is overdue whatever its patterns say.
        """
        if not self.skip or until <= since:
            return max(until - since, timedelta(0))
        start = max(since, until - SKIP_LOOKBACK)
        minute = timedelta(minutes=1)
        sampled = 0
        when = start
        while when < until:
            if self.skipped(when) is None:
                sampled += 1
            when += minute
        return (start - since) + sampled * minute


@dataclass(frozen=True)
class Config:
    database_url: str = 'postgresql:///braindongle'
    inbox: Path = Path('/var/lib/braindongle/inbox')
    archive: Path = Path('/var/lib/braindongle/archive')
    slack_channel: str | None = None
    slack_allowed_users: tuple[str, ...] = ()
    secrets_file: Path | None = None
    secrets_credential: str | None = None
    embed_url: str | None = None
    embed_model: str | None = None
    llm_url: str | None = None
    llm_model: str | None = None
    judge: bool = False  # judge a lesson's evidence before it goes live (turn on after `bdongle judge score`)
    serve_host: str = '127.0.0.1'
    serve_port: int = 8765
    hosts: dict[str, HostConfig] = field(default_factory=dict)
    approvals_enabled: bool = False
    approval_click_evidence: bool = False
    approvals_live_enabled: bool = False
    approval_dgx_tunnel: bool = False
    decision_url: str | None = None
    decision_model: str | None = None
    decision_screen: bool = False
    decision_nightly: bool = False


def _reject_unknown(table: dict[str, Any], allowed: set[str], where: str) -> None:
    unknown = sorted(set(table) - allowed)
    if unknown:
        raise ValueError(f'unknown config key(s) in {where}: {", ".join(unknown)}')


def _string(table: dict[str, Any], key: str, default: str) -> str:
    value = table.get(key, default)
    if type(value) is not str:
        raise ValueError(f'config key {key} must be a string, got {value!r}')
    return value


SLACK_USER = re.compile(r'[UW][A-Z0-9]{8,}')
SLACK_CHANNEL = re.compile(r'[CG][A-Z0-9]{8,}')
CREDENTIAL_NAME = re.compile(r'[A-Za-z0-9_-]+')
PULL_SSH = re.compile(r'^ssh://(?:[^@/:\s]+@)?(?P<host>[^@/:\s-][^@/:\s]*)(?::(?P<port>\d+))?/?$')


def _http_with_host(url: str) -> bool:
    try:
        parts = urlsplit(url)
        return parts.scheme in ('http', 'https') and bool(parts.hostname)
    except ValueError:
        return False


def _decision_config(data: dict[str, Any]) -> tuple[str | None, str | None]:
    if 'decision_url' not in data and 'decision_model' not in data:
        return None, None
    url, model = data.get('decision_url'), data.get('decision_model')
    if not isinstance(url, str) or not isinstance(model, str) or not model.strip():
        raise ValueError('decision_url and decision_model must be set together with a nonempty model')
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError('decision_url must be a base HTTP(S) URL') from None
    if (
        parts.scheme not in ('http', 'https')
        or not parts.hostname
        or parts.path not in ('', '/')
        or (port is not None and port == 0)
        or parts.netloc.endswith(':')
        or any(char.isspace() or ord(char) < 32 or char in '\\?#@' for char in url)
    ):
        raise ValueError('decision_url must be a base HTTP(S) URL with a host and optional port')
    return url, model.strip()


def _pull(name: str, value: Any) -> str | None:
    if value is None:
        return None
    if type(value) is str and value == 'local':
        return value
    match = PULL_SSH.match(value) if type(value) is str else None
    if match is None or (match['port'] is not None and not 1 <= int(match['port']) <= 65535):
        raise ValueError(f'pull in [hosts.{name}] must be "local" or ssh://[user@]host[:port], got {value!r}')
    return value


def _skip(name: str, value: Any) -> tuple[cron.Cron, ...]:
    if type(value) is not list or not all(type(v) is str for v in value):
        raise ValueError(f'skip in [hosts.{name}] must be a list of cron patterns, got {value!r}')
    try:
        return tuple(cron.parse(v) for v in value)
    except ValueError as exc:
        raise ValueError(f'skip in [hosts.{name}]: {exc}') from None


def _host(name: str, table: Any) -> HostConfig:
    if not isinstance(table, dict):
        raise TypeError(f'[hosts.{name}] must be a table')
    _reject_unknown(table, {'max_silent_nights', 'pull', 'skip'}, f'[hosts.{name}]')
    nights = table.get('max_silent_nights', 1)
    if type(nights) is not int:  # an exact check: bool is an int subclass and must not pass
        raise ValueError(f'max_silent_nights in [hosts.{name}] must be an integer, got {nights!r}')
    return HostConfig(
        max_silent_nights=nights, pull=_pull(name, table.get('pull')), skip=_skip(name, table.get('skip', []))
    )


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
            'slack_channel',
            'slack_allowed_users',
            'secrets_file',
            'secrets_credential',
            'embed_url',
            'embed_model',
            'llm_url',
            'llm_model',
            'approvals_enabled',
            'approval_click_evidence',
            'approvals_live_enabled',
            'approval_dgx_tunnel',
            'decision_url',
            'decision_model',
            'decision_screen',
            'decision_nightly',
            'judge',
            'serve_host',
            'serve_port',
            'hosts',
        },
        'top level',
    )
    defaults = Config()
    hosts = data.get('hosts', {})
    if not isinstance(hosts, dict):
        raise TypeError('hosts must be a table')
    channel = _string(data, 'slack_channel', '')
    if channel and not SLACK_CHANNEL.fullmatch(channel):
        raise ValueError(f'config key slack_channel must be a Slack channel ID like C0123456789, got {channel!r}')
    users = data.get('slack_allowed_users', [])
    if type(users) is not list or not all(type(u) is str and SLACK_USER.fullmatch(u) for u in users):
        raise ValueError('slack_allowed_users must be a list of Slack user IDs')
    secrets_file = _string(data, 'secrets_file', '')
    secrets_credential = _string(data, 'secrets_credential', '')
    if secrets_credential and not CREDENTIAL_NAME.fullmatch(secrets_credential):
        raise ValueError('config key secrets_credential must match [A-Za-z0-9_-]+')
    if secrets_file and secrets_credential:
        raise ValueError('set only one of secrets_file and secrets_credential, not both')
    embed_url = _string(data, 'embed_url', '')
    embed_model = _string(data, 'embed_model', '')
    if bool(embed_url) != bool(embed_model):
        raise ValueError('embed_url and embed_model must be set together (one is missing or empty)')
    if embed_url and not _http_with_host(embed_url):
        raise ValueError('config key embed_url must be an http:// or https:// URL with a host')
    if embed_url and not embed_url.endswith('/'):
        embed_url += '/'
    llm_url = _string(data, 'llm_url', '')
    llm_model = _string(data, 'llm_model', '')
    if bool(llm_url) != bool(llm_model):
        raise ValueError('llm_url and llm_model must be set together (one is missing or empty)')
    if llm_url and not _http_with_host(llm_url):
        raise ValueError('config key llm_url must be an http:// or https:// URL with a host')
    if llm_url and not llm_url.endswith('/'):
        llm_url += '/'
    decision_url, decision_model = _decision_config(data)
    decision_screen = data.get('decision_screen', False)
    if type(decision_screen) is not bool:
        raise ValueError('config key decision_screen must be true or false')
    if decision_screen and decision_url is None:
        raise ValueError('decision_screen needs decision_url and decision_model')
    decision_nightly = data.get('decision_nightly', False)
    if type(decision_nightly) is not bool:
        raise ValueError('config key decision_nightly must be true or false')
    if decision_nightly and decision_url is None:
        raise ValueError('decision_nightly needs decision_url and decision_model')
    approvals_enabled = data.get('approvals_enabled', False)
    if type(approvals_enabled) is not bool:
        raise ValueError('config key approvals_enabled must be true or false')
    approval_click_evidence = data.get('approval_click_evidence', False)
    if type(approval_click_evidence) is not bool:
        raise ValueError('config key approval_click_evidence must be true or false')
    approvals_live_enabled = data.get('approvals_live_enabled', False)
    approval_dgx_tunnel = data.get('approval_dgx_tunnel', False)
    if type(approvals_live_enabled) is not bool or type(approval_dgx_tunnel) is not bool:
        raise ValueError('approval live and tunnel settings must be true or false')
    judge = data.get('judge', defaults.judge)
    if type(judge) is not bool:
        raise ValueError(f'config key judge must be true or false, got {judge!r}')
    serve_host = _string(data, 'serve_host', defaults.serve_host)
    if not serve_host:
        raise ValueError('config key serve_host must not be empty')
    serve_port = data.get('serve_port', defaults.serve_port)
    if type(serve_port) is not int or not 1 <= serve_port <= 65535:  # exact check: bool is an int subclass
        raise ValueError(f'config key serve_port must be an integer from 1 to 65535, got {serve_port!r}')
    database_url = _string(data, 'database_url', defaults.database_url)
    return Config(
        database_url=os.environ.get('BDONGLE_DATABASE_URL') or database_url,
        inbox=Path(_string(data, 'inbox', str(defaults.inbox))),
        archive=Path(_string(data, 'archive', str(defaults.archive))),
        slack_channel=channel or None,
        slack_allowed_users=tuple(users),
        secrets_file=Path(secrets_file) if secrets_file else None,
        secrets_credential=secrets_credential or None,
        embed_url=embed_url or None,
        embed_model=embed_model or None,
        llm_url=llm_url or None,
        llm_model=llm_model or None,
        approvals_enabled=approvals_enabled,
        approval_click_evidence=approval_click_evidence,
        approvals_live_enabled=approvals_live_enabled,
        approval_dgx_tunnel=approval_dgx_tunnel,
        decision_url=decision_url,
        decision_model=decision_model,
        decision_screen=decision_screen,
        decision_nightly=decision_nightly,
        judge=judge,
        serve_host=serve_host,
        serve_port=serve_port,
        hosts={name: _host(name, table) for name, table in hosts.items()},
    )
