"""Collect private practice cases from already ingested evidence."""

from collections import Counter, deque
from collections.abc import Iterator
from pathlib import PurePosixPath
from typing import Any

import psycopg
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from brain_dongle.practice_archive import CALLS, Call, digest, kind
from brain_dongle.practice_scope import same_client


def collect(
    conn: psycopg.Connection, dry_run: bool, *, summary: bool = False
) -> tuple[Counter[str], list[str], list[str]]:
    with conn.transaction(force_rollback=dry_run):
        conn.execute("select pg_advisory_xact_lock(hashtextextended('bdongle practice:' || current_schema(), 0))")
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

            counts[category] += 1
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

    matched = 0
    for host, source_id, snapshot, fingerprint, old, _, link in _observations(conn):
        counts['source'] += 1
        if not summary:
            counts['source:approval'] += 1
        if link:
            matched += link['reported_decision'] != 'unknown'
            continue
        counts['unresolved'] += 1
        if not isinstance(snapshot, dict):
            continue
        case_id = digest(['observation', host, source_id])
        if old is not None:
            counts['duplicate' if old == fingerprint else 'conflict'] += 1
            if old != fingerprint and not summary:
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
    total = conn.execute(
        "select count(*) from approval_click_events where namespace='live' and kind='tool_decision'"
    ).fetchone()
    assert total
    counts['unmatched_reports'] = total[0] - matched
    return counts, ids, conflicts


# Compute ambiguity before joining reports. Count all rivals (even a
# conflicted click) and missing folders, then require one proven chain.
# Grouping in Postgres lets collection stream even a large single session.
_OBSERVATIONS = """
with clicks as (
    select a.*, payload->'session_id' as session, payload->'call_id' as call,
           jsonb_build_array(payload->'session_id',payload->'turn_id',payload->'cwd',payload->'command',
                             payload->'project',payload->'git_common_dir',payload->'git_remote',
                             payload->'permission_class') as scope
      from approval_click_events a join approval_hosts h using(host)
     where namespace='live' and occurred_at >= h.enrolled_at and (%(host)s::text is null or host=%(host)s)
), pre as (
    select *, count(*) over(partition by host,session,call) as per_call,
              count(*) over(partition by host,scope) as per_scope
      from clicks where kind='pre_tool_use'
), decisions as (
    select *, count(*) over(partition by host,call) as per_call from clicks where kind='tool_decision'
), requests as (
    select e.*, jsonb_build_array(snapshot->'session_id',snapshot->'turn_id',snapshot->'cwd',snapshot->'command',
                                snapshot->'project',snapshot->'git_common_dir',snapshot->'git_remote',
                                snapshot->'permission_class') as scope
      from decision_events e where e.kind='approval' and (%(host)s::text is null or host=%(host)s)
), archive as (
    select p.id, p.host, native_session, native_id, evidence,
           count(*) over(partition by p.host,native_session,evidence#>'{input,command}',evidence#>'{input,cwd}') as rivals,
           bool_or(coalesce(evidence#>>'{input,cwd}','')='') over(
             partition by p.host,native_session,evidence#>'{input,command}') as missing_cwd
      from practice_cases p join approval_hosts h using(host)
     where origin='archive' and source='codex' and (%(host)s::text is null or p.host=%(host)s)
       and evidence#>'{input,command}' is not null and not (evidence->'input' ? 'wrapper')
       and coalesce(evidence->>'kind','direct')='direct'
), matches as (
    select r.id, a.native_id, a.evidence, b.event_id as pre_id, d.event_id as decision_id,
           d.payload, count(*) over(partition by a.id) as per_case
      from requests r join approval_hosts h using(host)
      join clicks p on p.host=r.host and p.kind='permission_request' and p.event_id=r.source_id and p.scope=r.scope
      join pre b on b.host=r.host and b.scope=r.scope
      left join decisions d on d.host=b.host and d.call=b.call
      join archive a on a.host=r.host and to_jsonb(a.native_session)=b.session and to_jsonb(a.native_id)=b.call
     where r.created_at>=h.enrolled_at and r.snapshot->'request_id'=to_jsonb(r.source_id)
       and jsonb_typeof(r.snapshot->'turn_id')='string' and r.snapshot->>'turn_id'<>''
       and r.snapshot->'cwd'=a.evidence#>'{input,cwd}' and r.snapshot->'command'=a.evidence#>'{input,command}'
       and (a.evidence#>>'{input,project}' is null or r.snapshot->>'project' is null
            or a.evidence#>'{input,project}'=r.snapshot->'project')
       and (select count(distinct field) from unnest(array[
           a.evidence#>'{scope,client_id}',r.snapshot->'client_id',p.payload->'client_id',
           b.payload->'client_id',d.payload->'client_id']) field where field <> 'null'::jsonb) <= 1
       and a.rivals=1 and not a.missing_cwd and b.per_call=1 and b.per_scope=1
       and p.source_proven and not p.conflicted and b.source_proven and not b.conflicted
       and (d.event_id is null or (d.per_call=1 and d.scope=r.scope and d.source_proven and not d.conflicted))
)
select r.host,r.source_id,r.snapshot,r.fingerprint,o.fingerprint,m.native_id,m.evidence,
       m.pre_id,m.decision_id,m.payload,p.model,p.route
  from requests r left join matches m on m.id=r.id and m.per_case=1
  left join practice_cases o on o.origin='observation' and o.host=r.host and o.source='approval'
                             and o.native_session='' and o.native_id=r.source_id
  left join decision_cases c on c.event_id=r.id left join decision_predictions p on p.case_id=c.id
 order by r.id
"""


def _observations(conn: psycopg.Connection, host: str | None = None) -> Iterator[tuple]:
    with conn.cursor(name='practice_links') as rows:
        rows.itersize = 128
        rows.execute(_OBSERVATIONS, {'host': host})
        for row in rows:
            machine, source_id, snapshot, fingerprint, old, call, evidence, pre, event, decision, model, route = row
            link = None
            if (
                kind('archive', evidence, 'codex') == 'direct'
                and kind('observation', snapshot) == 'direct'
                and same_client(snapshot.get('client_id'))
                and snapshot.get('client', 'codex') == 'codex'
                and snapshot.get('host', machine) == machine
            ):
                link = {
                    'request_id': source_id,
                    'project': snapshot.get('project') or 'unknown',
                    'prediction': {'model': model, 'route': route} if route is not None else 'unknown',
                    'reported_decision': (
                        {
                            'decision': decision.get('decision', 'unknown'),
                            'source': decision.get('source', 'unknown'),
                            'event_id': event,
                        }
                        if decision
                        else 'unknown'
                    ),
                    'evidence_ids': [pre, source_id, *([event] if event is not None else [])],
                }
            yield machine, source_id, snapshot, fingerprint, old, call, link


def linked_report(
    conn: psycopg.Connection,
    host: str,
    source: str,
    session: str,
    call: str,
    evidence: dict[str, Any],
    cache: dict | None = None,
) -> dict[str, Any] | None:
    """Return a report only when the authenticated native identity chain is unique."""
    if source != 'codex' or kind('archive', evidence, source) != 'direct':
        return None
    request = evidence['input']
    if not request.get('cwd'):
        return None
    if cache is None:
        cache = {}
    if host not in cache:
        with conn.transaction():
            cache[host] = {
                (snapshot['session_id'], native_id, snapshot['command'], snapshot['cwd']): link
                for _, _, snapshot, _, _, native_id, link in _observations(conn, host)
                if link
            }
    return cache[host].get((session, call, request['command'], request['cwd']))
