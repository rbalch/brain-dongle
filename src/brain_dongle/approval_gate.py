"""Check and record one-request approvals. The caller returns an allow only after commit."""

from dataclasses import dataclass
from datetime import UTC, datetime
from time import monotonic
from typing import Any

from psycopg import Connection
from psycopg.types.json import Jsonb

from brain_dongle import approval_hosts as hosts
from brain_dongle import approval_rules, approval_transport, decision_policy
from brain_dongle.config import Config

ALLOW = {'hookSpecificOutput': {'hookEventName': 'PermissionRequest', 'decision': {'behavior': 'allow'}}}
# Leave time for the hook to validate and return the reply within its three-second limit.
REQUEST_SECONDS = 2.0
HOOK_SECONDS = 2.25


@dataclass(frozen=True)
class Check:
    policy: dict[str, Any]
    scope: approval_rules.Scope
    rule: approval_rules.Rule
    live_since: datetime
    transport: approval_transport.Transport


def model_transport(cfg: Config, timeout: float = 2.0) -> approval_transport.Transport:
    return approval_transport.classify(
        cfg.decision_url,
        timeout=timeout,
        peer=cfg.approval_tailscale_peer,
        allow_insecure=cfg.allow_insecure_approval_transport,
    )


def transport_ready(cfg: Config, transport: approval_transport.Transport) -> bool:
    if transport.kind in ('https', 'tailscale'):
        return True
    if transport.kind == 'loopback':
        return cfg.approval_dgx_tunnel
    return transport.kind in ('lan', 'insecure') and cfg.allow_insecure_approval_transport


def tunnel_ready(cfg: Config) -> bool:
    return transport_ready(cfg, model_transport(cfg))


def configured(cfg: Config, transport: approval_transport.Transport | None = None) -> bool:
    return bool(
        cfg.approvals_enabled
        and cfg.approval_click_evidence
        and cfg.approvals_live_enabled
        and cfg.decision_model
        and transport_ready(cfg, transport or model_transport(cfg))
    )


def lock_modes(conn: Connection) -> None:
    conn.execute("select pg_advisory_xact_lock(hashtext('approval_project_modes'))")


def disable(conn: Connection) -> int:
    with conn.transaction():
        lock_modes(conn)
        return conn.execute('update approval_projects set live_since = null where live_since is not null').rowcount


def policy_for(conn: Connection, cfg: Config) -> dict[str, Any] | None:
    active = decision_policy.effective(conn)
    if active is None or active['model'] != cfg.decision_model or active['profile'] not in ('policy', 'memory'):
        return None
    try:
        draft = decision_policy.validate(active['draft'])
    except decision_policy.PolicyError:
        return None
    return active if set(draft['approval']) <= draft['thresholds'].keys() else None


def proven(fields: dict[str, Any]) -> bool:
    return (
        fields.get('tool') == 'Bash'
        and fields.get('reviewer') == 'user'
        and fields.get('transport') in ('https', 'loopback')
        and hosts.proven_path(fields.get('codex_version'), fields.get('reviewer'))
    )


def candidate(
    conn: Connection,
    cfg: Config,
    host: str,
    fields: dict[str, Any],
    ends_at: float,
    *,
    checked_scope: approval_rules.Scope | None = None,
    transport: approval_transport.Transport | None = None,
) -> Check | None:
    transport = transport or model_transport(cfg, max(0, ends_at - monotonic()))
    if not configured(cfg, transport) or not proven(fields) or monotonic() >= ends_at:
        return None
    project = hosts.project_from_fields(fields)
    when = datetime.fromisoformat(fields['time'])
    if project is None or not -1 <= (datetime.now(UTC) - when).total_seconds() <= HOOK_SECONDS:
        return None
    row = conn.execute(
        'select live_since from approval_projects where host = %s and common_dir = %s and remote = %s',
        (host, project.common_dir, project.remote),
    ).fetchone()
    if row is None or row[0] is None or when <= row[0]:
        return None
    policy = policy_for(conn, cfg)
    if policy is None:
        return None
    ends_at = min(ends_at, monotonic() + policy['draft']['deadline_seconds'])
    scope = checked_scope or approval_rules.resolve_request(fields, ends_at=ends_at)
    rule = approval_rules.eligible_for(conn, host, scope, when) if scope else None
    return Check(policy, scope, rule, row[0], transport) if scope and rule else None


def passes(draft: dict[str, Any], answers: dict[str, Any]) -> bool:
    questions = draft['approval']
    return answers.keys() == questions.keys() and all(
        answers[name]['probabilities']['yes'] > 0.5
        and answers[name]['probabilities']['yes'] >= draft['thresholds'][name]
        for name in questions
    )


def record(
    conn: Connection,
    cfg: Config,
    host: str,
    token: str,
    fields: dict[str, Any],
    case_id: int,
    initial: Check,
    answers: dict[str, Any] | None,
    latency_ms: float,
    memory: list[dict[str, Any]],
    error: str | None,
    ends_at: float,
) -> bool:
    draft = initial.policy['draft']
    checked_scope = None
    if answers is not None and passes(draft, answers) and monotonic() < ends_at:
        checked_scope = approval_rules.resolve_request(fields, ends_at=ends_at)
    allowed = False
    with conn.transaction():
        if checked_scope == initial.scope and monotonic() < ends_at:
            lock_modes(conn)
            # Label correction also takes the case row before the host lock.
            conn.execute('select id from decision_cases where id = %s for update', (case_id,))
            veto = conn.execute(
                "select 1 from current_decision_labels where case_id = %s and source = 'review' and answer = 'ask'",
                (case_id,),
            ).fetchone()
            if veto is None and approval_rules.lock_host(conn, host) and hosts.authenticate(conn, token) == host:
                conn.execute('select 1 from approval_projects where trust_id = %s for share', (initial.rule.trust_id,))
                conn.execute("select pg_advisory_xact_lock(hashtext('decision_policy_activations'))")
                current = candidate(conn, cfg, host, fields, ends_at, checked_scope=checked_scope)
                allowed = current == initial and monotonic() < ends_at
        if allowed:
            audit = {
                'rule_id': initial.rule.id,
                'rule_generation': initial.rule.generation,
                'grant_source': initial.rule.grant_source,
                'vote_ids': initial.rule.vote_ids,
                'grant_evidence': initial.rule.evidence_id,
                'policy_activation_id': initial.policy['activation_id'],
                'score_run_id': initial.policy['run_id'],
                'retrieved_review_ids': [item['review_id'] for item in memory],
            }
            if initial.scope.pull:
                audit.update(pr=initial.scope.pull.number, base=initial.scope.pull.base, head=initial.scope.pull.head)
            conn.execute(
                "update decision_cases set evidence = evidence || jsonb_build_object('approval_audit', %s::jsonb) "
                'where id = %s',
                (Jsonb(audit), case_id),
            )
        conn.execute(
            'update decision_predictions set probabilities=%s, latency_ms=%s, error=%s, route=%s where case_id=%s',
            (
                Jsonb(answers) if answers is not None else None,
                latency_ms,
                error,
                'allow' if allowed else 'abstain',
                case_id,
            ),
        )
    return allowed and monotonic() < ends_at


def demo(conn: Connection, host: str) -> None:
    """Exercise the click and rule stores in a schema the transaction always rolls back."""
    from uuid import uuid4

    from psycopg import sql

    from brain_dongle import clicks, db

    schema = sql.Identifier(f'approval_fixture_{uuid4().hex}')
    project = '/synthetic/approval-fixture'
    common = f'{project}/.git'
    remote = 'github.com/synthetic/sample'
    fields = {
        'cwd': project,
        'project': project,
        'git_common_dir': common,
        'git_remote': remote,
        'permission_class': approval_rules.LOCAL_BASH,
        'session_id': 'synthetic-session',
        'command': 'make test',
    }

    def event(kind: str, **extra: str | bool) -> dict[str, Any]:
        return {
            **fields,
            **extra,
            'kind': kind,
            'event_id': str(uuid4()),
            'time': datetime.now(UTC).isoformat(),
            'version': clicks.VERSION,
        }

    with conn.transaction(force_rollback=True):
        conn.execute(sql.SQL('create schema {}').format(schema))
        conn.execute(sql.SQL('set local search_path = {}').format(schema))
        db.migrate(conn, db.default_migrations_dir())
        conn.execute(
            'insert into approval_hosts (host, credential_hash) values (%s, %s)',
            (host, f'fixture:{uuid4().hex}'),
        )
        conn.execute(
            'insert into approval_projects (host, common_dir, remote) values (%s, %s, %s)', (host, common, remote)
        )
        for number in range(1, 5):
            fields['turn_id'] = f'synthetic-turn-{number}'
            candidate_fields = {**fields, 'tool': 'Bash', 'time': datetime.now(UTC).isoformat()}
            rule = approval_rules.eligible(conn, host, candidate_fields)
            if number == 4:
                assert rule and len(rule.vote_ids) == 3
                draft = {**decision_policy.STOCK_DRAFT, 'thresholds': {'delegate': 0.9}}
                assert passes(draft, {'delegate': {'probabilities': {'yes': 0.9}}})
                print('4: eligible, synthetic policy passes')
                return
            assert rule is None
            print(f'{number}: manual')
            call = f'synthetic-call-{number}'
            clicks.record(conn, host, event('pre_tool_use', call_id=call), source_proven=True)
            clicks.record(conn, host, event('permission_request'), source_proven=True)
            clicks.record(
                conn,
                host,
                event('tool_decision', call_id=call, source='user', decision='approved', single_use=True),
                source_proven=True,
            )
