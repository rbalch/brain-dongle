"""Nightly health checks and the Slack post behind `bdongle alert`."""

import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import psycopg

from brain_dongle import dream, secrets, slack
from brain_dongle.config import Config

WINDOW = timedelta(hours=26)
UNFINISHED_AFTER = timedelta(hours=6)
NIGHT = timedelta(hours=24)
EMBED_GRACE = timedelta(hours=48)
DREAM_GRACE = timedelta(hours=48)
TEXT_CAP = 200


class DeliveryError(Exception):
    """The Slack post failed. The message is safe to print: it never holds a token."""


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
        # Time inside the host's skip patterns (a work laptop's weekend) is not counted as silent.
        if cfg.hosts[host].expected_time(last, now) // NIGHT > cfg.hosts[host].max_silent_nights:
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
    if cfg.embed_url and cfg.embed_model:
        waiting = conn.execute(
            'select count(*), min(built_at) from episodes e where e.built_at < %s and not exists'
            ' (select 1 from embeddings m where m.text_sha256 = e.embed_sha256 and m.model = %s)',
            (now - EMBED_GRACE, cfg.embed_model),
        ).fetchone()
        if waiting is not None and waiting[0] > 0:
            since = waiting[1].astimezone(UTC).date().isoformat()
            found.append(Alert('embed_behind', None, f'embedding behind: {waiting[0]} episodes waiting since {since}'))
    if cfg.llm_model:
        ready = dream.ready_count(conn, cfg.llm_model, now)
        if ready > 0:
            row = conn.execute(
                "select max(started_at) from dream_runs where model = %s and (reflected > 0 or status = 'ok')",
                (cfg.llm_model,),
            ).fetchone()
            last = row[0] if row else None
            if last is None or last < now - DREAM_GRACE:
                day = 'never' if last is None else last.astimezone(UTC).date().isoformat()
                found.append(
                    Alert('dream_behind', None, f'dreaming stuck: {ready} episodes waiting, last progress {day}')
                )
    return found


def post(cfg: Config, lines: list[str]) -> None:
    """Post the lines to the configured channel as the bot. Raises DeliveryError with no token in it."""
    try:
        token = secrets.load(cfg).slack_bot_token
    except secrets.SecretsError as exc:
        raise DeliveryError(str(exc)) from None
    if token is None:
        raise DeliveryError('no slack_bot_token in secrets')
    if cfg.slack_channel is None:
        raise DeliveryError('no slack_channel configured')
    try:
        slack.post(slack.client(token), cfg.slack_channel, 'braindongle\n' + '\n'.join(lines))
    except slack.SlackError as exc:
        raise DeliveryError(f'slack post failed: {exc}') from None
