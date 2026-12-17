"""Store observation-only approval requests and their model answers."""

import hashlib
import json
from time import monotonic

from psycopg.types.json import Jsonb

from brain_dongle import approval_hosts, db, systemone
from brain_dongle.config import Config

APPROVAL_STATE = {'command': 'git status'}
APPROVAL_QUESTIONS = {
    'read': {'type': 'noul', 'instructions': 'Does the command only inspect repository state?'},
    'action': {'type': 'choice', 'instructions': 'Classify the action.', 'criteria': {'inspect': None, 'run': None}},
    'score': {'type': 'score', 'instructions': 'How much can the command change?', 'criteria': ['0', '1', '2']},
}

VERSION = 'approval-observe-1'


def observe(cfg: Config, payload: dict[str, str], host: str, token: str, transport: str) -> bool | None:
    """Return false for a conflicting ID. Never retry an already recorded request."""
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=True)
    fingerprint = hashlib.sha256(raw.encode()).hexdigest()
    source_id = hashlib.sha256(payload['request_id'].encode()).hexdigest()
    key = f'{host}:{source_id}'
    with db.connect(cfg.database_url, connect_timeout=2) as conn:
        # A session lock covers the committed snapshot, model call and result, including concurrent retries.
        conn.execute('select pg_advisory_lock(hashtextextended(%s, 0))', (key,))
        try:
            row = conn.execute(
                'select fingerprint from decision_events where host=%s and kind=%s and source_id=%s',
                (host, 'approval', source_id),
            ).fetchone()
            if row:
                return row[0] == fingerprint
            with conn.transaction():
                # Hold enrollment through the observation write. Removal can proceed during model scoring.
                if (
                    conn.execute(
                        'select 1 from approval_hosts where host = %s and credential_hash = %s for key share',
                        (host, approval_hosts.digest(token)),
                    ).fetchone()
                    is None
                ):
                    return None
                project = approval_hosts.project_from_fields(payload)
                mode = approval_hosts.project_mode(conn, host, project)
                snapshot = {
                    **payload,
                    'request_id': source_id,
                    'transport': transport,
                    'project_trusted': mode is not None,
                }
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
                policy = conn.execute(
                    'insert into decision_policies (version, questions) values (%s, %s) '
                    'on conflict (version) do update set version=excluded.version returning id',
                    (VERSION, Jsonb(APPROVAL_QUESTIONS)),
                ).fetchone()
                assert policy is not None
                conn.execute(
                    'insert into decision_predictions (case_id, policy_id, model, questions, route, error) '
                    'values (%s, %s, %s, %s, %s, %s)',
                    (
                        case[0],
                        policy[0],
                        cfg.decision_model,
                        Jsonb(APPROVAL_QUESTIONS),
                        'abstain',
                        'model request interrupted',
                    ),
                )
            start = monotonic()
            answers = None
            error = None
            try:
                assert cfg.decision_url and cfg.decision_model
                if not approval_hosts.trusted_origin(cfg.decision_url):
                    raise ValueError('approval model connection needs a verified transport')
                answers = systemone.SystemOneClient(cfg.decision_url, cfg.decision_model).ask(
                    snapshot, APPROVAL_QUESTIONS
                )
            except (systemone.SystemOneError, ValueError):
                error = 'model request failed'
            conn.execute(
                'update decision_predictions set probabilities=%s, latency_ms=%s, error=%s where case_id=%s',
                (Jsonb(answers) if answers else None, (monotonic() - start) * 1000, error, case[0]),
            )
            return True
        finally:
            conn.execute('select pg_advisory_unlock(hashtextextended(%s, 0))', (key,))
