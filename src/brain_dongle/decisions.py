"""Store approval observations, model answers and committed routes."""

import hashlib
import json
import logging
from time import monotonic

from psycopg.types.json import Jsonb

from brain_dongle import (
    approval_gate,
    approval_hosts,
    approval_rules,
    approval_transport,
    db,
    decision_scores,
    systemone,
)
from brain_dongle.config import Config

APPROVAL_STATE = {'command': 'git status'}
APPROVAL_QUESTIONS = {
    'read': {'type': 'noul', 'instructions': 'Does the command only inspect repository state?'},
    'action': {'type': 'choice', 'instructions': 'Classify the action.', 'criteria': {'inspect': None, 'run': None}},
    'score': {'type': 'score', 'instructions': 'How much can the command change?', 'criteria': ['0', '1', '2']},
}

VERSION = 'approval-observe-1'


def observe(cfg: Config, payload: dict[str, str], host: str, token: str, transport: str, received_at: float) -> str:
    """A retry preserves the first case and may never return an allow."""
    ends_at = received_at + approval_gate.REQUEST_SECONDS
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    fingerprint = hashlib.sha256(raw.encode()).hexdigest()
    source_id = hashlib.sha256(payload['request_id'].encode()).hexdigest()
    key = f'{host}:{source_id}'
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        conn.execute('set statement_timeout = 1800')
        # A session lock covers the committed snapshot, model call and result, including concurrent retries.
        lock = conn.execute(
            "select hashtextextended(('decision_events'::regclass)::oid::text || ':' || %s, 0)", (key,)
        ).fetchone()
        assert lock is not None
        conn.execute('select pg_advisory_lock(%s)', lock)
        try:
            row = conn.execute(
                'select fingerprint from decision_events where host=%s and kind=%s and source_id=%s',
                (host, 'approval', source_id),
            ).fetchone()
            if row:
                return 'abstain' if row[0] == fingerprint else 'conflict'
            with conn.transaction():
                # Hold enrollment through the observation write. Removal can proceed during model scoring.
                if (
                    conn.execute(
                        'select 1 from approval_hosts where host = %s and credential_hash = %s for key share',
                        (host, approval_hosts.digest(token)),
                    ).fetchone()
                    is None
                ):
                    return 'unauthorized'
                project = approval_hosts.project_from_fields(payload)
                mode = approval_hosts.project_mode(conn, host, project)
                snapshot = {
                    **payload,
                    'request_id': source_id,
                    'transport': transport,
                    'project_trusted': mode is not None,
                }
                if approval_gate.proven(snapshot):
                    snapshot['permission_class'] = approval_rules.LOCAL_BASH
                event = conn.execute(
                    'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
                    'values (%s, %s, %s, %s, %s) returning id',
                    (
                        host,
                        'approval',
                        source_id,
                        Jsonb(snapshot),
                        fingerprint,
                    ),
                ).fetchone()
                assert event is not None
                case = conn.execute(
                    'insert into decision_cases (event_id, kind, evidence) values (%s, %s, %s) returning id',
                    (event[0], 'approval', Jsonb(snapshot)),
                ).fetchone()
                assert case is not None
                conn.execute(
                    'insert into decision_policies (version, questions) values (%s, %s) on conflict do nothing',
                    (VERSION, Jsonb(APPROVAL_QUESTIONS)),
                )
                conn.execute(
                    'insert into decision_predictions (case_id, policy_id, model, questions, route, error) '
                    "select %s, id, %s, questions, 'abstain', 'model request interrupted' "
                    'from decision_policies where version = %s',
                    (case[0], cfg.decision_model, VERSION),
                )
            check = approval_gate.candidate(conn, cfg, host, snapshot, ends_at)
            questions = APPROVAL_QUESTIONS
            state = snapshot
            memory = []
            if check:
                draft = check.policy['draft']
                questions = draft['approval']
                ends_at = min(ends_at, received_at + draft['deadline_seconds'])
                conn.execute(
                    'update decision_predictions set policy_id=%s, questions=%s where case_id=%s',
                    (check.policy['id'], Jsonb(questions), case[0]),
                )
                if check.policy['profile'] == 'memory' and monotonic() < ends_at:
                    memory = decision_scores.live_memory(conn, case[0], host, snapshot, draft['memory']['limit'])
                state = {'case': {**snapshot, 'host': host}, 'memory': memory}
            start = monotonic()
            answers = None
            error = None
            try:
                assert cfg.decision_url and cfg.decision_model
                model_transport = approval_transport.classify(
                    cfg.decision_url, timeout=max(0, ends_at - monotonic()), peer=cfg.approval_tailscale_peer
                )
                if model_transport.kind == 'blocked':
                    raise approval_transport.TransportBlocked(model_transport.report())
                if model_transport.kind == 'lan':
                    logging.getLogger(__name__).warning(model_transport.report())
                timeout = ends_at - monotonic()
                answers = systemone.SystemOneClient(
                    cfg.decision_url, cfg.decision_model, timeout=timeout, transport=model_transport
                ).ask(state, questions)
            except approval_transport.TransportBlocked as exc:
                error = str(exc)
            except systemone.SystemOneError as exc:
                detail = str(exc)
                error = detail if detail.startswith('Tailscale ') else 'model request failed'
            except ValueError:
                error = 'model request failed'
            latency = (monotonic() - start) * 1000
            if check:
                return (
                    'allow'
                    if approval_gate.record(
                        conn, cfg, host, token, snapshot, case[0], check, answers, latency, memory, error, ends_at
                    )
                    else 'abstain'
                )
            conn.execute(
                'update decision_predictions set probabilities=%s, latency_ms=%s, error=%s where case_id=%s',
                (Jsonb(answers) if answers else None, latency, error, case[0]),
            )
            return 'abstain'
        finally:
            conn.execute('select pg_advisory_unlock(%s)', lock)
