"""Collect private practice cases from already ingested evidence."""

from collections import Counter, deque
from pathlib import PurePosixPath
from typing import Any

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from brain_dongle.practice_archive import CALLS, Call, digest, kind


def collect(
    conn: psycopg.Connection, dry_run: bool, *, summary: bool = False
) -> tuple[Counter[str], list[str], list[str]]:
    with conn.transaction(force_rollback=dry_run):
        return _collect(conn, summary)


def _collect(conn: psycopg.Connection, summary: bool) -> tuple[Counter[str], list[str], list[str]]:
    ids: list[str] = []
    conflicts: list[str] = []
    counts: Counter[str] = Counter()
    # Keep the most recent direct requests only. Never put wrapper text
    # in another case, even when the two requests share a folder.
    history: deque[tuple[str, int, str]] = deque(maxlen=5)
    previous_session = None
    with conn.cursor(name='practice_calls', row_factory=class_row(Call)) as rows:
        rows.itersize = 128
        rows.execute(CALLS + ' order by s.host, s.source, s.source_session_id, t.seq, c.line, c.id')
        for row in rows:
            counts['source'] += 1
            if not summary:
                counts[f'source:{row.source}'] += 1
            session = row.host, row.source, row.session
            if previous_session != session:
                previous_session = session
                history.clear()
            category = row.category()
            if category not in ('wrappers', 'direct'):
                counts['unsupported' if category == 'other' else category] += 1
                if row.saved_id:
                    counts['conflict'] += 1
                    if not summary:
                        conflicts.append(row.saved_id)
                continue

            snapshot = row.snapshot(category)
            if row.saved_id and not row.matches(snapshot):
                counts['conflict'] += 1
                if not summary:
                    conflicts.append(row.saved_id)
                continue
            request = snapshot['input']
            cwd = request.get('cwd')
            path = PurePosixPath(cwd) if cwd else None
            prior = []
            if path and path.is_absolute() and '..' not in path.parts and str(path) == cwd:
                prior = [
                    {'seq': str(seq), 'command': command, 'result': 'unknown'}
                    for folder, seq, command in history
                    if folder == cwd and seq < row.seq
                ]
                history.append((cwd, row.seq, request['command']))
            result = {'state': row.outcome, 'result': row.output}
            case_id = row.id
            if row.saved_id:
                counts['duplicate'] += 1
            else:
                counts['new'] += 1
                if not summary:
                    ids.append(case_id)
                evidence = {**snapshot, 'display': {'previous': prior, 'task': 'unknown'}, 'outcome': result}
                conn.execute(
                    'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
                    "values (%s,'archive',%s,%s,%s,%s,%s,%s)",
                    (case_id, row.host, row.source, row.session, row.call, Jsonb(evidence), digest(snapshot)),
                )
            conn.execute(
                'insert into practice_case_outcomes (case_id,fingerprint,evidence) values (%s,%s,%s) '
                'on conflict do nothing',
                (case_id, digest(result), Jsonb(result)),
            )
    linked = set()
    linked_events = set()
    cache: dict[str, tuple[list[Any], list[Any]]] = {}
    with conn.cursor(name='practice_links') as archives:
        archives.itersize = 128
        archives.execute(
            'select host, source, native_session, native_id, evidence from practice_cases p '
            "where origin='archive' and source='codex' and exists "
            '(select 1 from approval_hosts h where h.host=p.host)'
        )
        for host, source, session, call, evidence in archives:
            report = linked_report(conn, host, source, session, call, evidence, cache)
            if report:
                linked.add((host, report['request_id']))
                linked_events.update((host, event_id) for event_id in report['evidence_ids'])
    observations = conn.execute(
        "select e.host,e.source_id,e.snapshot,e.fingerprint from decision_events e where e.kind='approval'"
    ).fetchall()
    for host, source_id, snapshot, fingerprint in observations:
        counts['source'] += 1
        counts['source:approval'] += 1
        if (host, source_id) in linked:
            continue
        counts['unresolved'] += 1
        old = conn.execute(
            "select fingerprint from practice_cases where origin='observation' and host=%s "
            "and source='approval' and native_session='' and native_id=%s",
            (host, source_id),
        ).fetchone()
        case_id = digest(['observation', host, source_id])
        if old:
            counts['duplicate' if old[0] == fingerprint else 'conflict'] += 1
            if old[0] != fingerprint and not summary:
                conflicts.append(case_id)
        else:
            counts['new'] += 1
            if not summary:
                ids.append(case_id)
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
                "values (%s,'observation',%s,'approval','',%s,%s,%s)",
                (case_id, host, source_id, Jsonb({**snapshot, 'possible_duplicate': True}), fingerprint),
            )
    events = conn.execute(
        "select host,event_id from approval_click_events where namespace='live' and kind='tool_decision'"
    ).fetchall()
    counts['unmatched_reports'] = sum((host, event_id) not in linked_events for host, event_id in events)
    return counts, ids, conflicts


def linked_report(
    conn: psycopg.Connection,
    host: str,
    source: str,
    session: str,
    call: str,
    evidence: dict[str, Any],
    cache: dict[str, tuple[list[Any], list[Any]]] | None = None,
) -> dict[str, Any] | None:
    """Return a report only when the authenticated native identity chain is unique."""
    if source != 'codex' or kind('archive', evidence, source) != 'direct':
        return None
    request = evidence['input']
    if not request.get('cwd'):
        return None
    rivals = conn.execute(
        "select evidence from practice_cases where origin='archive' and host=%s and source=%s "
        'and native_session=%s and native_id<>%s',
        (host, source, session, call),
    ).fetchall()
    if any(
        kind('archive', row[0], source) == 'direct'
        and row[0]['input']['command'] == request['command']
        and (not row[0].get('input', {}).get('cwd') or row[0]['input']['cwd'] == request['cwd'])
        for row in rivals
    ):
        return None
    if cache is None:
        cache = {}
    if host not in cache:
        rows = conn.execute(
            'select e.source_id, e.snapshot, e.created_at, h.enrolled_at, p.model, p.route '
            'from decision_events e join approval_hosts h on h.host=e.host '
            'left join decision_cases c on c.event_id=e.id left join decision_predictions p on p.case_id=c.id '
            "where e.host=%s and e.kind='approval'",
            (host,),
        ).fetchall()
        events = conn.execute(
            'select kind, event_id, payload, occurred_at, source_proven, conflicted from approval_click_events '
            "where namespace='live' and host=%s",
            (host,),
        ).fetchall()
        cache[host] = (rows, events)
    rows, events = cache[host]
    found = []
    for source_id, snapshot, created, enrolled, model, route in rows:
        if created < enrolled or snapshot.get('request_id') != source_id:
            continue
        if snapshot.get('session_id') != session or snapshot.get('cwd') != request['cwd']:
            continue
        if snapshot.get('command') != request['command'] or not snapshot.get('turn_id'):
            continue
        scope = (
            'session_id',
            'turn_id',
            'cwd',
            'command',
            'project',
            'git_common_dir',
            'git_remote',
            'permission_class',
        )
        scoped = [
            row for row in events if row[3] >= enrolled and all(row[2].get(key) == snapshot.get(key) for key in scope)
        ]
        competing_pre = [
            row
            for row in events
            if row[0] == 'pre_tool_use'
            and row[3] >= enrolled
            and row[2].get('session_id') == session
            and row[2].get('call_id') == call
        ]
        permission = [row for row in scoped if row[0] == 'permission_request' and row[1] == source_id]
        pre = [row for row in scoped if row[0] == 'pre_tool_use']
        decisions = [row for row in scoped if row[0] == 'tool_decision' and row[2].get('call_id') == call]
        other_decisions = [
            row
            for row in events
            if row[0] == 'tool_decision'
            and row[2].get('call_id') == call
            and row[3] >= enrolled
            and row not in decisions
        ]
        if (
            len(competing_pre) != 1
            or len(permission) != 1
            or len(pre) != 1
            or pre[0][2].get('call_id') != call
            or len(decisions) > 1
            or other_decisions
            or any(not row[4] or row[5] for row in [*permission, *pre, *decisions])
        ):
            continue
        decision = decisions[0][2] if decisions else {}
        found.append(
            {
                'request_id': source_id,
                'project': snapshot.get('project') or 'unknown',
                'prediction': {'model': model, 'route': route} if route is not None else 'unknown',
                'reported_decision': (
                    {
                        'decision': decision.get('decision', 'unknown'),
                        'source': decision.get('source', 'unknown'),
                        'event_id': decisions[0][1],
                    }
                    if decisions
                    else 'unknown'
                ),
                'evidence_ids': [pre[0][1], permission[0][1], *[event[1] for event in decisions]],
            }
        )
    return found[0] if len(found) == 1 else None
