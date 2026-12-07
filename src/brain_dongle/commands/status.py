"""`bdongle status`: per host last pull and per source counts, then the last ingest and quiet nights."""

import argparse
from datetime import UTC, date, datetime, timedelta
from typing import Any

import psycopg

from brain_dongle import config, db, dream, reflect
from brain_dongle.alert import last_attempts


def _fmt(ts: datetime | None) -> str:
    return 'never' if ts is None else ts.astimezone(UTC).strftime('%Y-%m-%d %H:%M')


def quiet_nights(conn: psycopg.Connection) -> int:
    """Consecutive UTC dates, newest run backwards, whose newest run is ok with 0 parse errors and had no alert."""
    runs = conn.execute(
        """
        select distinct on (d) (started_at at time zone 'UTC')::date as d, status, parse_errors
        from ingest_runs
        order by d desc, started_at desc, id desc
        """
    ).fetchall()
    alerted: set[date] = {r[0] for r in conn.execute("select (sent_at at time zone 'UTC')::date from alerts")}
    streak = 0
    expected: date | None = None
    for day, state, errors in runs:
        if (expected is not None and day != expected) or state != 'ok' or errors or day in alerted:
            break
        streak += 1
        expected = day - timedelta(days=1)
    return streak


def render(conn: psycopg.Connection, cfg: config.Config) -> list[str]:
    out: list[str] = []
    ships = dict(conn.execute('select host, max(shipped_at) from ships group by host').fetchall())
    files = conn.execute(
        'select host, source, count(distinct rel_path) from file_versions group by host, source order by 1, 2'
    ).fetchall()
    sessions = {
        (h, s): n for h, s, n in conn.execute('select host, source, count(*) from sessions group by 1, 2').fetchall()
    }
    commands = dict(conn.execute('select host, count(*) from shell_commands group by host').fetchall())
    attempts = last_attempts(conn)
    seen = [h for (h,) in conn.execute('select distinct host from pull_attempts').fetchall()]
    hosts = sorted({*cfg.hosts, *ships, *(h for h, _, _ in files), *seen})
    for host in hosts:
        out.append(f'{host}  last pull {_fmt(ships.get(host))}')
        if host in attempts:
            started, state, reason = attempts[host]
            out.append(f'  last attempt {_fmt(started)} {state}' + (f': {reason}' if reason else ''))
        for h, source, n_files in files:
            if h != host:
                continue
            if source == 'atuin':
                out.append(f'  {source}: files {n_files}, commands {commands.get(host, 0)}')
            else:
                out.append(f'  {source}: files {n_files}, sessions {sessions.get((host, source), 0)}')
    last = conn.execute(
        'select started_at, status, parse_errors from ingest_runs order by started_at desc, id desc limit 1'
    ).fetchone()
    if last is None:
        out.append('last ingest never')
    else:
        out.append(f'last ingest {_fmt(last[0])} {last[1]}, {last[2]} parse errors')
    out.append(f'quiet nights in a row: {quiet_nights(conn)}')
    total, corrected = conn.execute(
        'select count(*), count(*) filter (where corrections > 0) from episodes'
    ).fetchone() or (0, 0)
    embedded = 0
    if cfg.embed_model:
        row = conn.execute(
            'select count(*) from episodes e join embeddings m on m.text_sha256 = e.embed_sha256 and m.model = %s',
            (cfg.embed_model,),
        ).fetchone()
        embedded = row[0] if row else 0
    out.append(f'episodes {total} ({corrected} corrected), embedded {embedded}')
    out.extend(_dream_lines(conn, cfg))
    return out


def _dream_lines(conn: psycopg.Connection, cfg: config.Config) -> list[str]:
    out: list[str] = []
    rate = '-'
    model = cfg.llm_model
    if model:
        now = datetime.now(UTC)
        row = conn.execute(
            'select count(*) from reflections where model = %s and prompt_version = %s', (model, reflect.PROMPT_VERSION)
        ).fetchone()
        done = row[0] if row else 0
        last = conn.execute(
            'select started_at, status from dream_runs order by started_at desc, id desc limit 1'
        ).fetchone()
        when = 'never' if last is None else f'{_fmt(last[0])} {last[1]}'
        ready = dream.ready_count(conn, model, now)
        skipped = reflect.skipped_count(conn, model)
        tail = f', skipped {skipped}' if skipped else ''
        out.append(f'reflected {done} of {ready + done} ({model} {reflect.PROMPT_VERSION}), last dream {when}{tail}')
        repeats, corrections = dream.repeat_rate(conn, model, now - timedelta(days=7))
        rate = f'{repeats}/{corrections}'
    counts = dict(conn.execute('select status, count(*) from lessons group by status').fetchall())
    out.append(
        f'lessons {counts.get("live", 0)} live, {counts.get("candidate", 0)} candidate, {counts.get("killed", 0)} killed;'
        f' repeat corrections 7d {rate}'
    )
    sessions, served = conn.execute(
        'select count(*), coalesce(sum((select count(*) from serve_lessons l where l.serve_id = s.id)), 0)'
        " from serves s where s.at > now() - interval '24 hours'"
    ).fetchone() or (0, 0)
    out.append(f'served 24h: {sessions} sessions, {served} lessons')
    row = conn.execute(
        "select count(*) from remembered where filed_at is null and coalesce(error, '') not like 'gave up:%'"
    ).fetchone()
    if row and row[0]:
        out.append(f'remembered {row[0]} waiting')
    return out


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        for line in render(conn, cfg):
            print(line)
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('status', help='hosts, sources, last ingest and quiet nights')
    parser.set_defaults(handler=run)
