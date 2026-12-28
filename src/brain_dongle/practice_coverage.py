"""Read-only coverage of the archive and approval feeds."""

import argparse
import json
import os
import sys
from collections import defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any

import psycopg
from psycopg.rows import class_row, dict_row

from brain_dongle import alert, clicks, config, db, practice_archive
from brain_dongle.review_menu import PRACTICE_HELP, CoverageMenu

SOURCES = {'claude': 'Claude Code', 'codex': 'Codex', 'pi': 'Pi', 'atuin': 'atuin'}
OUTCOMES = ('ok', 'error', 'denied', 'interrupted', 'unknown')

# Use the same turn, source and file checks for call totals and practice.
CALL_LINKS = (
    'select a.call as source_call_id, ts, outcome, host, source, a.session as source_session_id, linked from ('
    + practice_archive.CALLS
    + ') a'
)

PRACTICE = (
    """select a.*, (
        select answer from practice_tags where case_id=a.saved_id order by revision desc limit 1
    ) as answer from ("""
    + practice_archive.CALLS
    + ') a where a.linked and a.ts between %(start)s and %(end)s'
)


@dataclass(frozen=True)
class _ReviewCall(practice_archive.Call):
    answer: str | None


def _empty_counts() -> dict[str, int]:
    return dict.fromkeys(
        (
            'direct',
            'wrappers',
            'other_wrappers',
            'questions',
            'unresolved',
            'other',
            'saved',
            'needs_tags',
            'wrapper_candidates',
        ),
        0,
    )


def _practice_counts(conn: psycopg.Connection, bounds: dict[str, datetime]):
    totals = defaultdict(_empty_counts)
    with conn.cursor(name='practice_coverage', row_factory=class_row(_ReviewCall)) as rows:
        rows.itersize = 128
        rows.execute(PRACTICE, bounds)
        for row in rows:
            counts = totals[row.host, row.source]
            category = row.category()
            counts[category] += 1
            if category not in ('direct', 'wrappers') or not row.saved_id:
                continue
            if not row.matches(row.snapshot(category)):
                continue
            counts['saved'] += 1
            if row.answer is None:
                counts['needs_tags'] += 1
            elif category == 'wrappers':
                counts['wrapper_candidates'] += 1
    return totals


ACTIVITY = (
    """
with call_links as (
"""
    + CALL_LINKS
    + """
), records as (
    select s.host, s.source, 'sessions' as kind, s.started_at as native_at, null::text as outcome,
           (f.host, f.source) = (s.host, s.source) as linked
    from sessions s join file_versions f on f.id = s.file_version_id
    union all
    select host, source, 'calls', ts, outcome, linked from call_links
    union all
    select c.host, 'atuin', 'commands', c.ts, null, (f.host, f.source) = (c.host, 'atuin')
    from shell_commands c join file_versions f on f.id = c.file_version_id
    where c.deleted_at is null
)
select host, source, kind, outcome,
       max(native_at) filter (where linked) as latest,
       count(*) filter (where linked and native_at >= %(start)s) as dated,
       count(*) filter (where linked and native_at is null) as undated,
       count(*) filter (where not linked and (native_at >= %(start)s or native_at is null)) as gaps
from records
where native_at <= %(end)s or native_at is null
group by host, source, kind, outcome
"""
)

APPROVALS = """
with classified as (
    select e.host,
           case when p.latency_ms is null then 'pending'
                when nullif(p.error, '') is not null then 'failed'
                when jsonb_typeof(p.probabilities #> '{delegate,noul}') = 'number' then
                    case when (p.probabilities #>> '{delegate,noul}')::numeric between 0 and 1
                         then 'valid_delegate' else 'missing_delegate' end
                else 'missing_delegate'
           end as result
    from decision_events e
    left join decision_cases c on c.event_id = e.id and c.kind = 'approval'
    left join decision_predictions p on p.case_id = c.id
    where e.kind = 'approval' and e.created_at between %(start)s and %(end)s
)
select host, result, count(*) from classified group by host, result
"""

RECEIPTS = (
    """
with call_links as (
"""
    + CALL_LINKS
    + """
), receipts as (
    select e.host, e.kind,
           case when e.payload->>'source' in ('user', 'reviewer', 'automated_reviewer', 'config', 'hook')
                then e.payload->>'source' else 'unknown' end as reported_by,
           e.payload->>'session_id' as session_id, e.payload->>'call_id' as call_id,
           not e.conflicted and e.payload->>'decision' in ('approved', 'denied', 'approved_for_session') as decision,
           count(*) filter (where e.kind = 'tool_decision') over
               (partition by e.host, e.payload->>'session_id', e.payload->>'call_id') as reports_per_call
    from approval_click_events e join approval_hosts h on h.host = e.host
    where e.namespace = %(namespace)s
      and e.occurred_at between greatest(h.enrolled_at, %(start)s) and %(end)s
      and e.received_at between h.enrolled_at and %(end)s
)
select r.host, r.kind, r.reported_by, count(*) as total,
       count(c.source_call_id) as matched
from receipts r
left join call_links c on c.linked and c.source = 'codex' and c.host = r.host
    and c.source_call_id = r.call_id and c.source_session_id = r.session_id
    and c.ts between %(start)s and %(end)s
    and r.kind = 'tool_decision' and r.decision and r.reports_per_call = 1
group by r.host, r.kind, r.reported_by
"""
)


def _stamp(when: datetime | None) -> str | None:
    return when.astimezone(UTC).isoformat(timespec='seconds') if when is not None else None


def _source(
    source: str, pull_status: str, pull_failure: bool, files: dict, activity: list[dict], start: datetime
) -> dict:
    counts = dict.fromkeys(('sessions', 'calls', 'commands', 'undated_sessions', 'undated_calls'), 0)
    outcomes = dict.fromkeys(OUTCOMES, 0)
    gaps = 0
    latest = max((r['latest'] for r in activity if r['latest'] is not None), default=None)
    for row in activity:
        kind = row['kind']
        counts[kind] += row['dated']
        if kind != 'commands':
            counts[f'undated_{kind}'] += row['undated']
        if kind == 'calls':
            outcomes[row['outcome']] += row['dated']
        gaps += row['gaps']
    file_at = files.get('last_file')
    if pull_status == 'absent':
        status = 'absent'
    elif pull_status == 'error':
        status = 'failed pull'
    elif latest is not None and latest >= start:
        status = 'current'
    elif latest is not None or (file_at is not None and file_at < start):
        status = 'stale'
    else:
        status = 'unknown'

    if pull_failure:
        diagnostic = 'Check host reachability and its scheduled pull.'
    elif status == 'absent':
        diagnostic = f'Check whether {SOURCES[source]} is used on this host.'
    elif files.get('parse_errors'):
        diagnostic = 'Check the ingest log for parser errors.'
    elif gaps:
        diagnostic = 'Check file ownership and links from calls through turns to sessions.'
    elif status == 'current':
        diagnostic = 'Check the evidence feed if a reviewer report is missing.'
    elif pull_status == 'ok' and not files:
        diagnostic = 'Check ingest for the files from the last pull.'
    else:
        diagnostic = 'Check the source path and latest pull.'
    return {
        'source': source,
        'status': status,
        'source_pull_status': pull_status,
        'last_seen': _stamp(latest),
        'last_file': _stamp(file_at),
        'files': files.get('total', 0),
        'parse_errors': files.get('parse_errors', 0),
        'link_gaps': gaps,
        **counts,
        'outcomes': outcomes,
        'known_decisions': 0 if source == 'codex' else None,
        'diagnostic': diagnostic,
    }


def _host(
    host: str,
    start: datetime,
    end: datetime,
    cfg: config.Config,
    latest_ship: dict,
    latest_attempt: tuple[datetime, str] | None,
) -> dict:
    shipped = latest_ship.get('shipped_at')
    configured = cfg.hosts.get(host)
    if latest_attempt and latest_attempt[1] in ('failed', 'unreachable'):
        state = latest_attempt[1]
    elif shipped is None:
        state = 'missing history'
    else:
        stale = (
            shipped < start
            if configured is None
            else (configured.expected_time(shipped, end) > timedelta(days=configured.max_silent_nights))
        )
        state = 'stale' if stale else 'current'
    return {
        'host': alert.clean(host),
        'status': state,
        'last_pull': _stamp(shipped),
        'last_attempt': {'at': _stamp(latest_attempt[0]), 'status': latest_attempt[1]} if latest_attempt else None,
    }


def report(conn: psycopg.Connection, cfg: config.Config, days: int) -> dict:
    """Take one snapshot, with no writes or host access."""
    end = datetime.now(UTC)
    start = end - timedelta(days=min(days, (end.date() - datetime.min.date()).days))
    bounds = {'start': start, 'end': end}
    with conn.transaction(), conn.cursor(row_factory=dict_row) as cur:
        conn.execute('set transaction isolation level repeatable read, read only')
        ships = {
            row['host']: row
            for row in cur.execute(
                'select distinct on (host) host, shipped_at,'
                " jsonb_strip_nulls(jsonb_build_object('claude', sources#>>'{claude,status}',"
                " 'codex', sources#>>'{codex,status}', 'pi', sources#>>'{pi,status}',"
                " 'atuin', sources#>>'{atuin,status}')) as statuses"
                ' from ships order by host, shipped_at desc'
            )
        }
        attempts = {
            h: (at, status)
            for h, at, status in conn.execute(
                "select distinct on (host) host, started_at, status from pull_attempts where status = 'ok'"
                ' order by host, id desc'
            )
        }
        attempts.update({host: (at, status) for host, (at, status, _) in alert.last_attempts(conn).items()})
        files = {
            (row['host'], row['source']): row
            for row in cur.execute(
                'select host, source, max(seen_at) as last_file, count(distinct rel_path) as total,'
                ' count(*) filter (where parse_error is not null) as parse_errors'
                ' from file_versions group by host, source'
            )
        }
        activity: dict[tuple[str, str], list[dict]] = {}
        for row in cur.execute(ACTIVITY, bounds):
            activity.setdefault((row['host'], row['source']), []).append(row)
        practice = _practice_counts(conn, bounds)
        approvals: dict[str, dict[str, int]] = {}
        for host, result, total in conn.execute(APPROVALS, bounds):
            approvals.setdefault(host, {})[result] = total
        receipts: dict[str, list[dict]] = {}
        for row in cur.execute(RECEIPTS, {**bounds, 'namespace': clicks.LIVE}):
            receipts.setdefault(row['host'], []).append(row)
        enrolled = {host: at for host, at in conn.execute('select host, enrolled_at from approval_hosts')}
        ingest = cur.execute(
            'select started_at, status, parse_errors from ingest_runs order by started_at desc, id desc limit 1'
        ).fetchone()
        observed = {
            h
            for (h,) in conn.execute(
                "select host from decision_events where kind = 'approval'"
                ' union select host from sessions union select host from shell_commands'
                ' union select host from approval_click_events where namespace = %s',
                (clicks.LIVE,),
            )
        }
    hosts = {*cfg.hosts, *ships, *attempts, *enrolled, *observed, *(h for h, _ in files)}
    rows = []
    for host in sorted(hosts):
        ship = ships.get(host, {})
        statuses = ship.get('statuses', {})
        sources = [
            _source(
                source,
                statuses[source] if statuses.get(source) in ('ok', 'absent', 'error') else 'unknown',
                attempts.get(host, (None, 'unknown'))[1] in ('failed', 'unreachable'),
                files.get((host, source), {}),
                activity.get((host, source), []),
                start,
            )
            for source in SOURCES
        ]
        for row in sources:
            if row['source'] != 'atuin':
                row['practice'] = practice[host, row['source']]
        receipt_totals: dict[str, dict[str, int]] = {}
        matched = unmatched = 0
        for row in receipts.get(host, []):
            receipt_totals.setdefault(row['kind'], {})[row['reported_by']] = row['total']
            matched += row['matched']
            if row['kind'] == 'tool_decision':
                unmatched += row['total'] - row['matched']
        next(s for s in sources if s['source'] == 'codex')['known_decisions'] = matched
        predictions = dict.fromkeys(('pending', 'failed', 'valid_delegate', 'missing_delegate'), 0)
        predictions.update(approvals.get(host, {}))
        feed_status, next_step = _feed(host in enrolled, bool(receipt_totals), unmatched)
        rows.append(
            {
                **_host(host, start, end, cfg, ship, attempts.get(host)),
                'sources': sources,
                'approvals': {'requests': sum(predictions.values()), **predictions},
                'receipts': receipt_totals,
                'receipts_since': _stamp(max(start, enrolled[host])) if host in enrolled else None,
                'unmatched_reports': unmatched,
                'feed_status': feed_status,
                'feed_diagnostic': next_step,
            }
        )
    unattributed = sum(row['gaps'] for row in activity.get((None, None), []))
    return {
        'days': days,
        'start': _stamp(start),
        'end': _stamp(end),
        'hosts': rows,
        'unattributed_link_gaps': unattributed,
        'ingest': {**ingest, 'started_at': _stamp(ingest['started_at'])} if ingest else None,
    }


def _feed(enrolled: bool, has_receipts: bool, unmatched: int) -> tuple[str, str]:
    if not enrolled:
        return 'unknown', 'Check whether this host is enrolled for approval evidence.'
    if not has_receipts:
        return 'absent feed', 'Check the Codex evidence hook and delivery to the server.'
    if unmatched:
        return 'unmatched reports', 'Check for missing Codex sessions or duplicate decision reports.'
    return 'receipts present', 'Check the archived calls for execution outcomes.'


def _practice_line(row: dict) -> str:
    return 'Practice · ' + ', '.join(f'{name.replace("_", " ")} {n}' for name, n in row['practice'].items())


def _source_line(row: dict) -> str:
    outcomes = ', '.join(f'{name} {total}' for name, total in row['outcomes'].items())
    activities = f'sessions {row["sessions"]} ({row["undated_sessions"]} undated), calls {row["calls"]}'
    known = row['known_decisions'] if row['known_decisions'] is not None else 'unknown'
    activities += f' ({row["undated_calls"]} undated), outcomes {outcomes}, known decisions {known}'
    if row['source'] == 'atuin':
        activities = f'shell commands {row["commands"]}'
    return (
        f'{row["source"]}  {row["status"]}  {activities}, files {row["files"]}, link gaps {row["link_gaps"]}\n'
        f'    last seen {row["last_seen"] or "unknown"}, last file {row["last_file"] or "unknown"}, '
        f'pull source {row["source_pull_status"]}, parse errors {row["parse_errors"]}\n    {row["diagnostic"]}'
    )


def render(value: dict[str, Any]) -> list[str]:
    out = [f'Collection over {value["days"]} rolling days', f'From {value["start"]} through {value["end"]}']
    ingest = value['ingest']
    out.append(
        f'Latest ingest {ingest["started_at"]} {ingest["status"]}, parse errors {ingest["parse_errors"]}'
        if ingest
        else 'Latest ingest unknown'
    )
    out.append(f'Unattributed link gaps {value["unattributed_link_gaps"]}')
    if not value['hosts']:
        out.append('No configured or observed hosts. Check the collector configuration.')
    for host in value['hosts']:
        attempt = host['last_attempt']
        latest_attempt = f'{attempt["status"]} {attempt["at"]}' if attempt else 'unknown'
        out.append(
            f'\n{host["host"]}  {host["status"]}  last pull {host["last_pull"] or "unknown"}'
            f'  last attempt {latest_attempt}'
        )
        for source in host['sources']:
            out.append(f'  {_source_line(source)}')
            if 'practice' in source:
                out.append(f'    {_practice_line(source)}')
        counts = ', '.join(f'{name.replace("_", " ")} {total}' for name, total in host['approvals'].items())
        out.append(f'  Approval {counts}')
        out.append(f'  Evidence feed {host["feed_status"]}, unmatched reports {host["unmatched_reports"]}')
        out.append(f'    {host["feed_diagnostic"]}')
        if host['receipts_since']:
            out.append(f'    Receipts since {host["receipts_since"]}')
        for kind, sources in host['receipts'].items():
            counts = ', '.join(f'{source} {total}' for source, total in sorted(sources.items()))
            out.append(f'    {kind} reports  {counts}')
    return out


def menu_data(value: dict) -> SimpleNamespace:
    rows = []
    for host in value['hosts']:
        attempt = (host['last_attempt'] or {}).get('status', 'unknown')
        for source in host['sources']:
            key = source['source']
            detail = [
                f'Pull {attempt} · {source["status"]}',
                source['diagnostic'],
                f'Files {source["files"]} · parse errors {source["parse_errors"]} · link gaps {source["link_gaps"]}',
            ]
            if key == 'atuin':
                detail.append(f'{source["commands"]} shell commands. Approval evidence unknown.')
            else:
                detail.extend(
                    [
                        f'Sessions {source["sessions"]} · {source["undated_sessions"]} undated',
                        f'Tool calls {source["calls"]} · {source["undated_calls"]} undated',
                        _practice_line(source),
                        'Outcomes ' + ', '.join(f'{name} {n}' for name, n in source['outcomes'].items()),
                    ]
                )
            detail.append(f'Host evidence feed {host["feed_status"]}. {host["feed_diagnostic"]}')
            detail.append(f'Host reports with no matching call {host["unmatched_reports"]}')
            detail.append(
                'Host approval ' + ', '.join(f'{name.replace("_", " ")} {n}' for name, n in host['approvals'].items())
            )
            rows.append(
                (
                    host['host'],
                    SOURCES[key],
                    source['calls'] if key != 'atuin' else None,
                    source['known_decisions'],
                    (source['last_seen'] or 'unknown')[:10],
                    '\n'.join(detail),
                )
            )
    help_lines = [
        'A missed pull can mean the host was asleep or unreachable. Check its latest attempt.',
        'Unmatched reports lack a unique archived call. A reported user decision alone cannot prove a click.',
        'Shell history counts atuin entries. It cannot tell you whether anyone approved a call.',
        'Pick a row with the arrows. Enter opens evidence. Esc returns to the table.',
    ]
    return SimpleNamespace(
        coverage=rows,
        badge='LAB',
        label_short='LAB',
        coverage_title=f'Window · {value["days"]}d',
        help={
            'Check sources': help_lines,
            **{key: PRACTICE_HELP[key] for key in ('Reveal', 'Mistakes', 'Context and edits')},
        },
    )


def _tty(screen, value: dict) -> None:
    CoverageMenu(screen, 'coverage', menu_data(value)).run()


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        value = report(conn, cfg, args.days)
    if args.json:
        print(json.dumps(value, sort_keys=True))
    elif sys.stdin.isatty() and sys.stdout.isatty() and os.environ.get('TERM', 'dumb') != 'dumb':
        from brain_dongle import practice_views

        practice_views.run(cfg, 1, days=args.days)
    else:
        print('\n'.join(render(value)))
    return 0


def _positive_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('days must be a positive integer') from exc
    if days < 1:
        raise argparse.ArgumentTypeError('days must be a positive integer')
    return days


def register(commands) -> None:
    parser = commands.add_parser(
        'coverage',
        help='show collection and approval evidence gaps by host and source',
        description='Review archive and approval evidence for each configured or observed host.',
    )
    parser.add_argument('--days', type=_positive_days, default=7, metavar='N', help='positive rolling days (default 7)')
    parser.add_argument('--json', action='store_true', help='print aggregate data as JSON without opening the table')
    parser.set_defaults(handler=run)
