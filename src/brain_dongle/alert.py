"""Nightly health checks and the Slack webhook post behind `bdongle alert`."""

import http.client
import json
import os
import unicodedata
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import psycopg

from brain_dongle.config import Config

WINDOW = timedelta(hours=26)
UNFINISHED_AFTER = timedelta(hours=6)
NIGHT = timedelta(hours=24)
TEXT_CAP = 200
POST_TIMEOUT = 10


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect is a failed delivery: never follow it."""

    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


class DeliveryError(Exception):
    """The webhook post failed. The message is safe to print: it never holds the URL."""


@dataclass(frozen=True)
class Alert:
    kind: str
    host: str | None
    message: str


def clean(value: object) -> str:
    """First line of untrusted text with control characters removed, capped."""
    first = next((line for line in str(value).splitlines() if line.strip()), '')
    return ''.join(c for c in first if not unicodedata.category(c).startswith('C'))[:TEXT_CAP]


def _stamp(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime('%Y-%m-%d %H:%M UTC')


def last_attempts(conn: psycopg.Connection) -> dict[str, tuple[datetime, str, str]]:
    """Per host, the newest pull attempt by id that is not ok: (started_at, status, cleaned error)."""
    rows = conn.execute(
        'select distinct on (host) host, started_at, status, error from pull_attempts order by host, id desc'
    ).fetchall()
    return {host: (started, state, clean(error or '')) for host, started, state, error in rows if state != 'ok'}


def _source_errors(host: str, sources: Any) -> list[Alert]:
    if not isinstance(sources, dict):
        return []
    found: list[Alert] = []
    for name in sorted(sources):
        info = sources[name]
        if not isinstance(info, dict) or info.get('status') != 'error':
            continue
        reason = clean(info.get('error') or '') or 'unknown'
        found.append(Alert('source_error', host, f'{host}: {clean(name)} failed: {reason}'))
    return found


def collect(
    conn: psycopg.Connection, cfg: Config, now: datetime, service_result: str | None, exit_status: str | None
) -> list[Alert]:
    """Run every check in order and return one alert per failure."""
    found: list[Alert] = []
    newest = conn.execute(
        'select id, started_at, status, parse_errors, error from ingest_runs order by started_at desc, id desc limit 1'
    ).fetchone()
    current = newest if newest is not None and newest[1] >= now - WINDOW else None
    if current is not None:
        run_id, started, state, parse_errors, error = current
        if state == 'failed':
            found.append(Alert('ingest_failed', None, f'ingest failed: {clean(error or "") or "unknown"}'))
        elif state == 'running' and started < now - UNFINISHED_AFTER:
            found.append(Alert('ingest_failed', None, f'ingest did not finish (run {run_id})'))
        elif state == 'ok' and parse_errors > 0:
            found.append(Alert('parse_errors', None, f'ingest: {parse_errors} parse errors'))
    if service_result and service_result != 'success' and (current is None or current[2] != 'failed'):
        status = clean(exit_status) if exit_status else '?'
        found.append(Alert('ingest_failed', None, f'ingest unit failed: {clean(service_result)} (exit {status})'))
    if current is None:
        since = 'never' if newest is None else _stamp(newest[1])
        found.append(Alert('no_ingest', None, f'ingest has not run since {since}'))

    last_ship = dict(conn.execute('select host, max(shipped_at) from ships group by host').fetchall())
    attempts = last_attempts(conn)

    def attempt_suffix(host: str) -> str:
        if host not in attempts:
            return ''
        started, state, reason = attempts[host]
        return f'; last attempt {_stamp(started)} {state}' + (f': {reason}' if reason else '')

    for host in sorted(cfg.hosts):
        last = last_ship.get(host)
        if last is None:
            found.append(Alert('silent_host', host, f'{host} has never been pulled{attempt_suffix(host)}'))
            continue
        nights = (now - last) // NIGHT
        if nights > cfg.hosts[host].max_silent_nights:
            day = last.astimezone(UTC).date().isoformat()
            found.append(
                Alert(
                    'silent_host',
                    host,
                    f'{host} has not been pulled for {nights} nights (last {day}){attempt_suffix(host)}',
                )
            )
    for host in sorted(cfg.hosts):
        beat = conn.execute(
            'select sources from ships where host = %s order by shipped_at desc limit 1', (host,)
        ).fetchone()
        if beat is not None:
            found.extend(_source_errors(host, beat[0]))
    return found


def webhook_path(cfg: Config) -> Path | None:
    """Where the webhook URL lives: a systemd credential if configured, else the plain file, else nowhere."""
    if cfg.slack_webhook_credential is None:
        return cfg.slack_webhook_file
    directory = os.environ.get('CREDENTIALS_DIRECTORY')
    if not directory:
        raise DeliveryError('webhook credential unavailable: CREDENTIALS_DIRECTORY is not set')
    return Path(directory) / cfg.slack_webhook_credential


def post(cfg: Config, lines: list[str]) -> None:
    """POST the lines to the configured webhook. Raises DeliveryError without the URL or its path in it."""
    webhook_file = webhook_path(cfg)
    if webhook_file is None:
        raise DeliveryError('no slack webhook configured')
    try:
        url = webhook_file.read_text().strip()
    except (OSError, UnicodeDecodeError):
        raise DeliveryError('webhook file missing or unreadable') from None
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc:
        raise DeliveryError('webhook URL is not an http(s) URL')
    body = json.dumps({'text': 'braindongle\n' + '\n'.join(lines)}).encode()
    request = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.build_opener(_NoRedirect).open(request, timeout=POST_TIMEOUT):
            pass
    except urllib.error.HTTPError as exc:
        raise DeliveryError(f'webhook POST failed: HTTP {exc.code}') from None
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as exc:
        raise DeliveryError(f'webhook POST failed: {type(exc).__name__}') from None
