"""Private Codex click evidence. No observation changes the approval reply."""

from collections import Counter, defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb

from brain_dongle import approval_hosts as hosts
from brain_dongle import approval_rules

VERSION = 'codex-cli 0.178.0'
LIVE = 'live'
ROUTE = '/approval-evidence'
KINDS = frozenset(('pre_tool_use', 'permission_request', 'tool_decision'))
IDENTITY = ('project', 'git_common_dir', 'git_remote')
SCOPE = ('session_id', 'turn_id', 'cwd', 'command', *IDENTITY, 'permission_class')
REQUIRED = frozenset(('kind', 'event_id', 'session_id', 'time', 'version'))
FIELDS = REQUIRED | frozenset((*SCOPE, 'call_id', 'source', 'decision', 'single_use'))
Event = dict[str, Any]


def parse(payload: Event) -> Event | None:
    """Check the narrow wire format. A missing correlation field still records unknown evidence."""
    if not REQUIRED <= payload.keys() or payload.keys() - FIELDS:
        return None
    if any(
        type(value) is not str or not value.strip() or '\x00' in value
        for key, value in payload.items()
        if key != 'single_use'
    ):
        return None
    if (
        payload['kind'] not in KINDS
        or not hosts.CODEX_VERSION.fullmatch(payload['version'])
        or ('single_use' in payload and type(payload['single_use']) is not bool)
        or ('cwd' in payload and not hosts.canonical_path(payload['cwd']))
        or (
            any(key in payload for key in IDENTITY)
            and ('cwd' not in payload or hosts.project_from_fields(payload) is None)
        )
        or (payload['kind'] != 'tool_decision' and not {'turn_id', 'cwd', 'command'} <= payload.keys())
    ):
        return None
    try:
        when = datetime.fromisoformat(payload['time'])
    except (OverflowError, ValueError):
        return None
    return payload if when.tzinfo is not None else None


def record(
    conn: psycopg.Connection, host: str, event: Event, *, namespace: str = LIVE, source_proven: bool = False
) -> None:
    """Keep the first payload for an ID. Retries only update receipt metadata."""
    with conn.transaction():
        enrolled = namespace == LIVE and approval_rules.lock_host(conn, host)
        proven, first = _record(conn, host, event, namespace, source_proven)
        if enrolled and (source_proven or proven):
            if proven and first and event['kind'] == 'permission_request' and event['version'] == VERSION:
                approval_rules.capture_github_scope(conn, host, event)
            approval_rules.reconcile(conn, host, votes(conn, host))


def _record(
    conn: psycopg.Connection, host: str, event: Event, namespace: str, source_proven: bool
) -> tuple[bool, bool]:
    row = conn.execute(
        'insert into approval_click_events (namespace, host, kind, event_id, occurred_at, payload, source_proven) '
        'values (%s, %s, %s, %s, %s, %s, %s) '
        'on conflict (namespace, host, kind, event_id) do update '
        'set deliveries = approval_click_events.deliveries + 1, '
        'conflicted = approval_click_events.conflicted or approval_click_events.payload <> excluded.payload '
        'returning source_proven, deliveries = 1',
        (namespace, host, event['kind'], event['event_id'], event['time'], Jsonb(event), source_proven),
    ).fetchone()
    assert row is not None
    return bool(row[0]), bool(row[1])


def authenticated_record(conn: psycopg.Connection, host: str, token: str, event: Event) -> bool:
    """Hold the current enrollment through the evidence write, as for observations."""
    with conn.transaction():
        enrolled = conn.execute(
            'select 1 from approval_hosts where host = %s and credential_hash = %s for key share',
            (host, hosts.digest(token)),
        ).fetchone()
        if enrolled is None:
            return False
        # 0.178.0 ships no turn/action in this telemetry and logs final resolution.
        # There is no independently verified live source in this release.
        record(conn, host, event)
    return True


def _events(conn: psycopg.Connection, host: str, namespace: str) -> list[tuple[Event, datetime, bool, int, bool]]:
    return conn.execute(
        'select payload, occurred_at, source_proven, deliveries, conflicted from approval_click_events '
        'where namespace = %s and host = %s order by occurred_at, '
        "case kind when 'pre_tool_use' then 0 when 'permission_request' then 1 else 2 end, event_id",
        (namespace, host),
    ).fetchall()


def _scope(event: Event) -> tuple[str | None, ...]:
    return tuple(event.get(field) for field in SCOPE)


def _call(event: Event) -> tuple[str, str | None]:
    return event['session_id'], event.get('call_id')


def _outcome(event: Event) -> str | None:
    match event.get('decision'):
        case 'approved_for_session':
            return 'cached'
        case 'timed_out' | 'timeout':
            return 'timeout'
        case 'abort' | 'cancelled':
            return 'cancelled'
    if event.get('source') != 'user':
        return {
            'reviewer': 'reviewer',
            'automated_reviewer': 'reviewer',
            'hook': 'hook',
            'config': 'config',
        }.get(event.get('source'), 'unknown_source')
    if event.get('single_use') is not True:
        return 'cached'
    if event.get('decision') not in ('approved', 'denied'):
        return 'unknown_decision'
    return None


def _decision_mismatch(pre: Event, decision: Event) -> str | None:
    if pre.get('turn_id') != decision.get('turn_id'):
        return 'wrong_turn'
    if pre.get('cwd') != decision.get('cwd') or pre.get('command') != decision.get('command'):
        return 'wrong_action'
    if any(pre.get(field) != decision.get(field) for field in IDENTITY):
        return 'wrong_identity'
    if pre.get('permission_class') != decision.get('permission_class'):
        return 'wrong_permission_class'
    return None


def _stream(conn: psycopg.Connection, host: str, namespace: str) -> tuple[list[Event], list[Event]]:
    verified: list[Event] = []
    excluded: list[Event] = []
    events: list[tuple[Event, datetime]] = []
    conflicts: set[tuple[str, str | None]] = set()
    conflicting_prompts: set[str] = set()

    def exclude(event: Event, reason: str, count: int = 1) -> None:
        excluded.append({'event_id': event['event_id'], 'kind': event['kind'], 'reason': reason, 'count': count})

    for event, when, proven, deliveries, conflicted in _events(conn, host, namespace):
        if deliveries > 1:
            exclude(event, 'duplicate', deliveries - 1)
        if conflicted:
            exclude(event, 'conflicting_event')
            if event['kind'] == 'permission_request':
                conflicting_prompts.add(event['event_id'])
            else:
                conflicts.add(_call(event))
        if event['version'] != VERSION:
            exclude(event, 'unsupported')
        elif not proven:
            exclude(event, 'unproven')
        elif event['kind'] != 'permission_request' and not event.get('call_id'):
            exclude(event, 'missing_id')
        else:
            events.append((event, when))

    # Multiple native records for a call can represent a retry or a changed outcome.
    # Both make the one-prompt proof ambiguous, irrespective of arrival order.
    pre_count = Counter(_call(e) for e, _ in events if e['kind'] == 'pre_tool_use')
    decision_count = Counter(_call(e) for e, _ in events if e['kind'] == 'tool_decision')
    open_calls: dict[tuple[str | None, ...], dict[tuple[str, str | None], datetime]] = defaultdict(dict)
    starts: dict[tuple[str, str | None], Event] = {}
    prompts: dict[tuple[str, str | None], tuple[Event, datetime]] = {}
    ambiguous: set[tuple[str, str | None]] = set()

    for event, when in events:
        kind, scope, call = event['kind'], _scope(event), _call(event)
        if kind == 'pre_tool_use':
            starts[call] = event
            open_calls[scope][call] = when
        elif kind == 'permission_request':
            candidates = [key for key, start in open_calls[scope].items() if start <= when]
            if not candidates:
                exclude(event, 'unmatched_permission')
            elif (
                event['event_id'] in conflicting_prompts
                or len(candidates) > 1
                or any(
                    key in prompts or key in ambiguous or pre_count[key] != 1 or open_calls[scope][key] == when
                    for key in candidates
                )
            ):
                ambiguous.update(candidates)
                exclude(event, 'ambiguous')
            else:
                prompts[candidates[0]] = (event, when)
        else:
            pre = starts.get(call)
            prompt = prompts.pop(call, None)
            if pre is not None:
                open_calls[_scope(pre)].pop(call, None)
            reason = _outcome(event)
            if reason is None and call in conflicts:
                reason = 'conflicting_call'
            if reason is None and pre is not None:
                reason = _decision_mismatch(pre, event)
            if reason is None and (pre is None or prompt is None or call in ambiguous or decision_count[call] != 1):
                reason = 'unmatched_decision'
            if reason is None and prompt is not None and prompt[1] >= when:
                reason = 'invalid_order'
            if reason is not None:
                exclude(event, reason)
            elif pre is not None and prompt is not None:
                verified.append(
                    {
                        'host': host,
                        **{field: event.get(field) for field in SCOPE},
                        'call_id': event['call_id'],
                        'source': event['source'],
                        'decision': event['decision'],
                        'time': event['time'],
                        'requested_at': pre['time'],
                        'evidence': [pre['event_id'], prompt[0]['event_id'], event['event_id']],
                    }
                )

    for call, (prompt, _) in prompts.items():
        if call not in ambiguous:
            exclude(prompt, 'awaiting_decision')
    for pending in open_calls.values():
        for call in pending:
            if call not in prompts and call not in ambiguous:
                exclude(starts[call], 'unmatched_call')
    return verified, excluded


def votes(conn: psycopg.Connection, host: str) -> list[Event]:
    return _stream(conn, host, LIVE)[0]


def exclusions(conn: psycopg.Connection, host: str) -> list[Event]:
    return _stream(conn, host, LIVE)[1]


def evidence_status(conn: psycopg.Connection, host: str) -> str:
    row = conn.execute(
        "select e.payload->>'version' from approval_click_events e join approval_hosts h on h.host = e.host "
        "where e.namespace = %s and e.host = %s and e.kind = 'tool_decision' and e.received_at >= h.enrolled_at "
        'order by e.received_at desc limit 1',
        (LIVE, host),
    ).fetchone()
    if row is None:
        return 'missing decision evidence'
    return 'unproven client fields' if row[0] == VERSION else 'unsupported client version'


def demo(conn: psycopg.Connection, host: str) -> None:
    """Run synthetic evidence through the same store and projection, then roll it back."""
    namespace = f'fixture:{uuid4()}'

    def deliver(kind: str, call: str | None = None, **fields: Any) -> Event:
        event: Event = {
            'kind': kind,
            'event_id': str(uuid4()),
            'session_id': 'synthetic-session',
            'turn_id': 'synthetic-turn',
            'version': VERSION,
            'cwd': '/synthetic/project',
            'command': 'make test',
            'time': datetime.now(UTC).isoformat(),
            **fields,
        }
        if call:
            event['call_id'] = call
        record(conn, host, event, namespace=namespace, source_proven=True)
        return event

    def decision(call: str, outcome: str) -> Event:
        return deliver('tool_decision', call, decision=outcome, source='user', single_use=True)

    with conn.transaction(force_rollback=True):
        for index, outcome in enumerate(('approved', 'approved', 'approved', 'approved_for_session', 'denied')):
            call = f'synthetic-call-{index}'
            deliver('pre_tool_use', call)
            deliver('permission_request')
            reply = decision(call, outcome)
            if index == 0:
                record(conn, host, reply, namespace=namespace, source_proven=True)
        deliver('pre_tool_use', 'synthetic-ambiguous-a')
        deliver('pre_tool_use', 'synthetic-ambiguous-b')
        deliver('permission_request')
        verified, excluded = _stream(conn, host, namespace)
    results = Counter(vote['decision'] for vote in verified)
    counts = Counter[str]()
    for item in excluded:
        counts[item['reason']] += item['count']
    print(f'Fixture human-clicks on {host}')
    print(f'{results["approved"]} distinct human approvals')
    for reason in ('cached', 'duplicate', 'ambiguous'):
        print(f'{reason}: {counts[reason]}')
    print(f'{results["denied"]} separate human refusal')
