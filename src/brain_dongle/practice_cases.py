"""Collect private practice cases from already ingested evidence."""

import hashlib
import json
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

import psycopg
from psycopg.types.json import Jsonb

from brain_dongle.parsers import claude, codex, pi

PARSERS = {'claude': claude.practice_action, 'codex': codex.practice_action, 'pi': pi.practice_action}
TOOLS = {'claude': {'Bash'}, 'codex': {'exec_command', 'shell_command'}, 'pi': {'bash'}}


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, default=str).encode()).hexdigest()


def collect(conn: psycopg.Connection, dry_run: bool) -> tuple[Counter[str], list[str], list[str]]:
    with conn.transaction(force_rollback=dry_run):
        return _collect(conn)


def _collect(conn: psycopg.Connection) -> tuple[Counter[str], list[str], list[str]]:
    ids: list[str] = []
    conflicts: list[str] = []
    counts: Counter[str] = Counter()
    rows = conn.execute(
        'select s.host, s.source, s.source_session_id, s.cwd, t.seq, t.source_turn_id, '
        'c.source_call_id, c.name, c.input, c.ts, c.outcome, c.output, '
        '(c.source=s.source and t.source=s.source and cf.host=s.host and tf.host=s.host and sf.host=s.host '
        'and cf.source=s.source and tf.source=s.source and sf.source=s.source) '
        'from tool_calls c join turns t on t.id=c.turn_id join sessions s on s.id=t.session_id '
        'join file_versions cf on cf.id=c.file_version_id join file_versions tf on tf.id=t.file_version_id '
        'join file_versions sf on sf.id=s.file_version_id '
        'order by s.host, s.source, s.source_session_id, t.seq, c.line'
    ).fetchall()
    previous: dict[tuple[str, str, str, str], list[dict[str, str]]] = {}
    for host, source, session, session_cwd, seq, turn, call, name, value, ts, outcome, output, consistent in rows:
        counts['source'] += 1
        counts[f'source:{source}'] += 1
        if not consistent:
            counts['unresolved'] += 1
            continue
        parser = PARSERS.get(source)
        if parser is None or name not in TOOLS.get(source, set()):
            counts['unsupported'] += 1
            continue
        action = parser(name, value)
        if action is None:
            counts['unresolved'] += 1
            continue
        command, description, cwd = action
        path = PurePosixPath(cwd) if cwd else None
        proven_cwd = bool(path and path.is_absolute() and '..' not in path.parts and str(path) == cwd)
        key = (host, source, session, cwd or '')
        history = previous.setdefault(key, []) if proven_cwd else []
        prior = [item for item in history if int(item['seq']) < seq]
        request = {
            'command': command,
            'description': description,
            'cwd': cwd,
            'time': ts.isoformat() if ts else None,
        }
        evidence: dict[str, Any] = {
            'input': request,
            'scope': {'branch': 'unknown', 'session_cwd': session_cwd},
            'provenance': {'turn': turn},
            'display': {'previous': prior, 'task': 'unknown'},
            'outcome': {'state': outcome, 'result': output},
        }
        if proven_cwd:
            history.append({'seq': str(seq), 'command': command, 'result': 'unknown'})
        fingerprint = _digest({'input': request, 'turn': turn})
        old = conn.execute(
            "select fingerprint from practice_cases where origin='archive' and host=%s and source=%s "
            'and native_session=%s and native_id=%s',
            (host, source, session, call),
        ).fetchone()
        case_id = _digest(['archive', host, source, session, call])
        if old:
            counts['duplicate' if old[0] == fingerprint else 'conflict'] += 1
            if old[0] != fingerprint:
                conflicts.append(case_id)
        else:
            counts['new'] += 1
            ids.append(case_id)
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
                "values (%s,'archive',%s,%s,%s,%s,%s,%s)",
                (case_id, host, source, session, call, Jsonb(evidence), fingerprint),
            )
        if old is None or old[0] == fingerprint:
            result = {'state': outcome, 'result': output}
            conn.execute(
                'insert into practice_case_outcomes (case_id,fingerprint,evidence) values (%s,%s,%s) '
                'on conflict do nothing',
                (case_id, _digest(result), Jsonb(result)),
            )
    linked = set()
    linked_events = set()
    archives = conn.execute(
        "select host, source, native_session, native_id, evidence from practice_cases where origin='archive'"
    ).fetchall()
    cache: dict[str, tuple[list[Any], list[Any]]] = {}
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
        case_id = _digest(['observation', host, source_id])
        if old:
            counts['duplicate' if old[0] == fingerprint else 'conflict'] += 1
            if old[0] != fingerprint:
                conflicts.append(case_id)
        else:
            counts['new'] += 1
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
    request = evidence.get('input', {})
    if source != 'codex' or not request.get('cwd'):
        return None
    rivals = conn.execute(
        "select evidence from practice_cases where origin='archive' and host=%s and source=%s "
        'and native_session=%s and native_id<>%s',
        (host, source, session, call),
    ).fetchall()
    if any(
        row[0].get('input', {}).get('command') == request['command']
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
