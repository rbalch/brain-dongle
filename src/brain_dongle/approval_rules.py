"""Track eligibility for a narrow set of Bash commands. No rule executes a command."""

import re
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import PurePosixPath
from typing import Any
from uuid import UUID

from psycopg import Connection
from psycopg.rows import class_row
from psycopg.types.json import Jsonb

from brain_dongle import approval_hosts as hosts
from brain_dongle import github_actions

LOCAL_BASH = 'local-bash'
MAKE_TARGETS = {'build', 'check', 'lint', 'test'}
PYTEST_FLAGS = {'-q', '-v', '-x', '--quiet', '--verbose', '--exitfirst', '--collect-only'}
_COMMAND = re.compile(r'[ A-Za-z0-9_./-]+')
_TEST_PATH = re.compile(r'tests(?:/[A-Za-z0-9_-]+)*(?:/[A-Za-z0-9_-]+\.py)?/?')
HELP = (
    'Supported commands are make with one target (build, check, lint or test), and uv run pytest'
    ' with literal paths under tests/ or flags -q, -v, -x, --quiet, --verbose, --exitfirst, --collect-only.'
    f' Requires verified local Bash permission scope. {github_actions.HELP}'
)


@dataclass(frozen=True)
class Scope:
    root: str
    common_dir: str
    remote: str
    relative_cwd: str
    action: tuple[str, ...]
    pull: github_actions.PullRequest | None = None


@dataclass(frozen=True)
class Trust:
    id: UUID
    at: datetime


@dataclass(frozen=True)
class State:
    status: str
    reset_at: datetime
    worktrees: tuple[str, ...] = ()
    vote_ids: tuple[str, ...] = ()
    grant_source: str | None = None
    generation: int = 0
    reason: str | None = None
    evidence_id: str | None = None
    eligible_after: datetime | None = None


@dataclass(frozen=True)
class Rule:
    id: int
    trust_id: UUID
    host: str
    common_dir: str
    remote: str
    relative_cwd: str
    action: list[str]
    permission_class: str
    status: str
    reset_at: datetime
    worktrees: list[str]
    vote_ids: list[str]
    grant_source: str | None
    generation: int
    reason: str | None
    evidence_id: str | None
    eligible_after: datetime | None
    current_trust: bool

    def state(self) -> State:
        return State(
            status=self.status,
            reset_at=self.reset_at,
            worktrees=tuple(self.worktrees),
            vote_ids=tuple(self.vote_ids),
            grant_source=self.grant_source,
            generation=self.generation,
            reason=self.reason,
            evidence_id=self.evidence_id,
            eligible_after=self.eligible_after,
        )


@dataclass(frozen=True)
class Grant:
    case_id: int
    host: str
    scope: Scope
    trust: Trust
    generation: int
    reset_at: datetime


@dataclass(frozen=True)
class Vote:
    id: str
    root: str
    started_at: datetime
    voted_at: datetime
    approved: bool


def _execution(fields: dict[str, Any]) -> Scope | None:
    # This class comes from a verified adapter. The pinned live client does not supply that proof.
    command = fields.get('command')
    if fields.get('permission_class') != LOCAL_BASH or not isinstance(command, str) or not _COMMAND.fullmatch(command):
        return None
    if any(not isinstance(fields.get(k), str) for k in ('cwd', 'project', 'git_common_dir', 'git_remote')):
        return None
    if not hosts.canonical_path(fields['cwd']):
        return None
    project = hosts.project_from_fields(fields)
    if project is None:
        return None
    argv = tuple(command.split())
    relative = str(PurePosixPath(fields['cwd']).relative_to(project.root))
    return Scope(project.root, project.common_dir, project.remote, relative, argv)


def _github(scope: Scope) -> bool:
    return scope.action[:2] == ('gh', 'pr')


def _resolve(scope: Scope, *, ends_at: float | None = None) -> Scope:
    if _github(scope):
        action = github_actions.parse(scope.action, scope.remote)
        pull = github_actions.resolve(action, ends_at=ends_at)
        return replace(scope, action=action.key(pull.base), pull=pull)
    argv = scope.action
    make = len(argv) == 2 and argv[0] == 'make' and argv[1] in MAKE_TARGETS
    pytest = argv[:3] == ('uv', 'run', 'pytest') and all(
        arg in PYTEST_FLAGS or _TEST_PATH.fullmatch(arg) for arg in argv[3:]
    )
    if not (make or pytest):
        raise ValueError('unsupported command or ambiguous execution scope')
    return scope


def _time(fields: dict[str, Any], key: str) -> datetime | None:
    value = fields.get(key)
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    return when if when.tzinfo is not None else None


def lock_host(conn: Connection, host: str) -> bool:
    """Serialize click projection, grants, corrections and revocations for one enrollment."""
    return (
        conn.execute('select 1 from approval_hosts where host = %s for no key update', (host,)).fetchone() is not None
    )


def _trust(conn: Connection, host: str, common: str, remote: str, *, lock: bool) -> Trust | None:
    query = 'select trust_id, trusted_at from approval_projects where host = %s and common_dir = %s and remote = %s'
    row = conn.execute(query + ' for share' if lock else query, (host, common, remote)).fetchone()
    return Trust(*row) if row else None


_RULES = """
    select r.id, r.trust_id, r.host, r.common_dir, r.remote, r.relative_cwd, r.action, r.permission_class,
           r.status, r.reset_at, r.worktrees, r.vote_ids, r.grant_source, r.generation, r.reason, r.evidence_id,
           r.eligible_after, p.trust_id is not null as current_trust
    from approval_rules r left join approval_projects p on p.trust_id = r.trust_id
"""


def _matching(conn: Connection, trust: Trust, scope: Scope) -> Rule | None:
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        return cursor.execute(
            _RULES + ' where r.trust_id = %s and r.relative_cwd = %s and r.action = %s',
            (trust.id, scope.relative_cwd, list(scope.action)),
        ).fetchone()


def get(conn: Connection, rule_id: int) -> Rule:
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        rule = cursor.execute(_RULES + ' where r.id = %s', (rule_id,)).fetchone()
    if rule is None:
        raise ValueError('unknown approval rule')
    return rule


def listing(conn: Connection, host: str, root: str) -> list[Rule]:
    if not hosts.canonical_path(root):
        raise ValueError('project must be a canonical absolute worktree path')
    project = hosts.project_from_fields(hosts.latest(conn, host, root))
    if project is None:
        raise ValueError('no unambiguous project identity for that host and path')
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        return cursor.execute(
            _RULES + ' where r.host = %s and r.common_dir = %s and r.remote = %s order by r.id',
            (host, project.common_dir, project.remote),
        ).fetchall()


def history(conn: Connection, rule_id: int) -> list[tuple[Any, ...]]:
    return conn.execute(
        'select changed_at, status, grant_source, vote_ids, reason, evidence_id, generation '
        'from approval_rule_history where rule_id = %s order by id',
        (rule_id,),
    ).fetchall()


def _eligible(conn: Connection, trust: Trust, scope: Scope, when: datetime) -> Rule | None:
    rule = _matching(conn, trust, scope)
    if rule is None or not rule.current_trust or rule.eligible_after is None or when <= rule.eligible_after:
        return None
    return rule


def eligible(conn: Connection, host: str, fields: dict[str, Any]) -> Rule | None:
    """Check an independently verified request. This is only evidence of eligibility."""
    match = eligible_match(conn, host, fields)
    return match[1] if match else None


def resolve_request(fields: dict[str, Any], *, ends_at: float | None = None) -> Scope | None:
    execution = _execution(fields) if fields.get('tool') == 'Bash' else None
    try:
        return _resolve(execution, ends_at=ends_at) if execution else None
    except ValueError:
        return None


def eligible_for(conn: Connection, host: str, scope: Scope, when: datetime) -> Rule | None:
    trust = _trust(conn, host, scope.common_dir, scope.remote, lock=False)
    return _eligible(conn, trust, scope, when) if trust and when > trust.at else None


def eligible_match(conn: Connection, host: str, fields: dict[str, Any]) -> tuple[Scope, Rule] | None:
    when = _time(fields, 'time')
    execution = _execution(fields)
    trust = _trust(conn, host, execution.common_dir, execution.remote, lock=False) if execution else None
    if when is None or trust is None or when <= trust.at:
        return None
    scope = resolve_request(fields)
    rule = eligible_for(conn, host, scope, when) if scope else None
    return (scope, rule) if scope and rule else None


def _write(conn: Connection, host: str, trust: Trust, scope: Scope, state: State, existing: Rule | None) -> Rule:
    if existing is not None and existing.state() == state:
        return existing
    row = conn.execute(
        """
        insert into approval_rules
            (trust_id, host, common_dir, remote, relative_cwd, action, permission_class, status,
             reset_at, worktrees, vote_ids, grant_source, generation, reason, evidence_id, eligible_after)
        values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        on conflict (trust_id, relative_cwd, action) do update set
            status = excluded.status, reset_at = excluded.reset_at, worktrees = excluded.worktrees,
            vote_ids = excluded.vote_ids, grant_source = excluded.grant_source, generation = excluded.generation,
            reason = excluded.reason, evidence_id = excluded.evidence_id, eligible_after = excluded.eligible_after,
            changed_at = clock_timestamp()
        returning id
        """,
        (
            trust.id,
            host,
            scope.common_dir,
            scope.remote,
            scope.relative_cwd,
            list(scope.action),
            LOCAL_BASH,
            state.status,
            state.reset_at,
            list(state.worktrees),
            list(state.vote_ids),
            state.grant_source,
            state.generation,
            state.reason,
            state.evidence_id,
            state.eligible_after,
        ),
    ).fetchone()
    assert row is not None
    _save_history(conn, row[0])
    return get(conn, row[0])


def _save_history(conn: Connection, rule_id: int) -> None:
    conn.execute(
        """
        insert into approval_rule_history
            (rule_id, status, vote_ids, grant_source, generation, worktrees, reason, evidence_id, changed_at)
        select id, status, vote_ids, grant_source, generation, worktrees, reason, evidence_id, changed_at
        from approval_rules where id = %s
        """,
        (rule_id,),
    )


def _vote_state(state: State, votes: list[Vote]) -> State:
    if state.status == 'revoked':
        return state
    refusal = next((v for v in reversed(votes) if not v.approved and v.voted_at > state.reset_at), None)
    if refusal:
        state = State(
            'suspended',
            refusal.voted_at,
            state.worktrees,
            generation=state.generation,
            reason='human refusal',
            evidence_id=refusal.id,
        )
    if state.grant_source == 'direct':
        return state
    found = [vote for vote in votes if vote.approved and vote.started_at > state.reset_at]
    ids = tuple(vote.id for vote in found)
    roots = tuple(sorted({*state.worktrees, *(vote.root for vote in votes)}))
    if len(found) >= 3:
        return replace(
            state,
            status='eligible',
            worktrees=roots,
            vote_ids=ids,
            grant_source='learned',
            eligible_after=found[2].voted_at,
        )
    status = 'suspended' if state.reason in ('human refusal', 'adverse review correction') else 'candidate'
    return replace(state, status=status, worktrees=roots, vote_ids=ids, grant_source=None, eligible_after=None)


def capture_github_scope(conn: Connection, host: str, fields: dict[str, Any]) -> None:
    """Bind GitHub facts to a first, verified permission delivery under the host lock."""
    execution = _execution(fields)
    when = _time(fields, 'time')
    if execution is None or when is None or not _github(execution):
        return
    trust = _trust(conn, host, execution.common_dir, execution.remote, lock=True)
    if trust is None or when <= trust.at:
        return
    try:
        scope = _resolve(execution)
    except ValueError:
        return
    assert scope.pull is not None
    conn.execute(
        'insert into approval_github_scopes (trust_id, permission_id, action, pr_number, head) '
        'values (%s, %s, %s, %s, %s) on conflict do nothing',
        (trust.id, fields['event_id'], list(scope.action), scope.pull.number, scope.pull.head),
    )


def github_votes(conn: Connection, rule: Rule, events: list[dict[str, Any]]) -> list[tuple[int, str, str]]:
    if tuple(rule.action[:2]) != ('gh', 'pr') or not rule.vote_ids:
        return []
    vote_ids = set(rule.vote_ids)
    by_permission = {e['evidence'][1]: e['evidence'][-1] for e in events if e['evidence'][-1] in vote_ids}
    return [
        (number, head, by_permission[permission])
        for permission, number, head in conn.execute(
            'select permission_id, pr_number, head from approval_github_scopes '
            'where trust_id = %s and permission_id = any(%s) and action = %s order by pr_number',
            (rule.trust_id, list(by_permission), rule.action),
        )
    ]


def reconcile(conn: Connection, host: str, events: list[dict[str, Any]]) -> None:
    """Refresh from verified events under the host lock, including late and invalidated evidence."""
    trust_by_project = {
        (common, remote): Trust(trust_id, trusted_at)
        for common, remote, trust_id, trusted_at in conn.execute(
            'select common_dir, remote, trust_id, trusted_at from approval_projects where host = %s for share',
            (host,),
        )
    }
    if not trust_by_project:
        return
    grouped: dict[tuple[UUID, str, tuple[str, ...]], list[Vote]] = defaultdict(list)
    scopes: dict[tuple[UUID, str, tuple[str, ...]], tuple[Scope, Trust]] = {}
    github_scopes = {
        (trust_id, permission): tuple(action)
        for trust_id, permission, action in conn.execute(
            'select trust_id, permission_id, action from approval_github_scopes where trust_id = any(%s)',
            ([trust.id for trust in trust_by_project.values()],),
        )
    }
    for fields in events:
        scope = _execution(fields)
        at, started = _time(fields, 'time'), _time(fields, 'requested_at')
        if scope is None or at is None or started is None:
            continue
        trust = trust_by_project.get((scope.common_dir, scope.remote))
        if trust is None or started <= trust.at:
            continue
        if _github(scope):
            action = github_scopes.get((trust.id, fields['evidence'][1]))
            if action is None:
                continue
            scope = replace(scope, action=action)
        else:
            try:
                scope = _resolve(scope)
            except ValueError:
                continue
        key = (trust.id, scope.relative_cwd, scope.action)
        scopes[key] = scope, trust
        grouped[key].append(Vote(fields['evidence'][-1], scope.root, started, at, fields['decision'] == 'approved'))
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        rows = cursor.execute(_RULES + ' where r.host = %s and p.trust_id is not null', (host,)).fetchall()
    existing = {(r.trust_id, r.relative_cwd, tuple(r.action)): r for r in rows}
    for key, rule in existing.items():
        trust = trust_by_project[(rule.common_dir, rule.remote)]
        scopes.setdefault(key, (Scope('', rule.common_dir, rule.remote, rule.relative_cwd, key[2]), trust))
    for key, (scope, trust) in scopes.items():
        rule = existing.get(key)
        before = rule.state() if rule else State('candidate', trust.at)
        after = _vote_state(before, grouped[key])
        _write(conn, host, trust, scope, after, rule)


def _trusted_case(conn: Connection, case_id: int, *, lock: bool) -> tuple[str, Scope, Trust, datetime, dict[str, Any]]:
    row = conn.execute(
        """
        select e.host, e.snapshot, e.created_at from decision_cases c join decision_events e on c.event_id = e.id
        where c.id = %s and c.kind = 'approval' and e.kind = 'approval'
        """,
        (case_id,),
    ).fetchone()
    if row is None:
        raise ValueError('unknown approval case')
    host, fields, recorded_at = row
    if not isinstance(fields, dict) or fields.get('tool') != 'Bash' or fields.get('permission_class') != LOCAL_BASH:
        raise ValueError('unsupported or unproven permission class; requires verified local Bash scope')
    scope = _execution(fields)
    if scope is None:
        raise ValueError('unsupported command or ambiguous execution scope')
    if fields.get('project_trusted') is not True or fields.get('transport') not in ('https', 'loopback'):
        raise ValueError('case needs verified project trust and transport')
    if lock and not lock_host(conn, host):
        raise ValueError('host enrollment is unavailable')
    trust = _trust(conn, host, scope.common_dir, scope.remote, lock=lock)
    if trust is None or recorded_at < trust.at:
        raise ValueError('case predates current project trust or belongs to an untrusted project')
    return host, scope, trust, recorded_at, fields


def inspect_case(conn: Connection, case_id: int) -> tuple[Scope, Rule | None]:
    _, execution, trust, recorded_at, _ = _trusted_case(conn, case_id, lock=False)
    scope = _resolve(execution)
    return scope, _eligible(conn, trust, scope, recorded_at)


def preview_grant(conn: Connection, case_id: int, *, lock: bool = False) -> Grant:
    host, execution, trust, _, _ = _trusted_case(conn, case_id, lock=lock)
    scope = _resolve(execution)
    existing = _matching(conn, trust, scope)
    return Grant(
        case_id,
        host,
        scope,
        trust,
        existing.generation if existing else 0,
        existing.reset_at if existing else trust.at,
    )


def _now(conn: Connection) -> datetime:
    row = conn.execute('select clock_timestamp()').fetchone()
    assert row is not None
    return row[0]


def grant(conn: Connection, preview: Grant) -> Rule:
    with conn.transaction():
        current = preview_grant(conn, preview.case_id, lock=True)
        if current != preview:
            raise ValueError('grant scope or rule authority changed; review and confirm again')
        scope, trust = current.scope, current.trust
        rule = _matching(conn, trust, scope)
        now = _now(conn)
        roots = tuple(sorted({scope.root, *(rule.worktrees if rule else [])}))
        state = State(
            'eligible',
            now,
            roots,
            grant_source='direct',
            generation=current.generation,
            reason='explicit grant',
            evidence_id=f'case {current.case_id}',
            eligible_after=now,
        )
        return _write(conn, current.host, trust, scope, state, rule)


def revoke(conn: Connection, rule_id: int) -> Rule:
    with conn.transaction():
        rule = get(conn, rule_id)
        lock_host(conn, rule.host)
        conn.execute(
            """
            update approval_rules set status = 'revoked', vote_ids = '{}', grant_source = null,
                generation = generation + 1, reset_at = clock_timestamp(), changed_at = clock_timestamp(),
                reason = 'explicit revoke', evidence_id = null, eligible_after = null
            where id = %s
            """,
            (rule_id,),
        )
        _save_history(conn, rule_id)
        return get(conn, rule_id)


def _github_correction(
    conn: Connection, case_id: int, host: str, trust: Trust, scope: Scope, fields: dict[str, Any]
) -> Rule | None:
    # Use evidence from the reviewed case. Its PR may have closed, moved or changed head.
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        direct = cursor.execute(
            _RULES
            + " where r.trust_id = %s and r.relative_cwd = %s and r.grant_source = 'direct' and r.evidence_id = %s",
            (trust.id, scope.relative_cwd, f'case {case_id}'),
        ).fetchall()
    if len(direct) == 1:
        return direct[0]
    # A committed live prediction has immutable command evidence even when the PR has moved.
    with conn.cursor(row_factory=class_row(Rule)) as cursor:
        live_rule = cursor.execute(
            _RULES + ' join decision_cases c on c.id = %s '
            'join decision_predictions d on d.case_id = c.id '
            "where r.trust_id = %s and r.relative_cwd = %s and d.route = 'allow' "
            "and c.evidence->'approval_audit'->'rule_id' = to_jsonb(r.id)",
            (case_id, trust.id, scope.relative_cwd),
        ).fetchone()
    if live_rule is not None:
        return live_rule
    identity = {key: fields.get(key) for key in ('session_id', 'turn_id', 'cwd', 'command', 'permission_class')}
    if not all(isinstance(value, str) and value for value in identity.values()):
        return None
    actions = conn.execute(
        """
        select distinct s.action from approval_github_scopes s join approval_click_events e
        on e.host = %s and e.namespace = 'live' and e.kind = 'permission_request' and e.event_id = s.permission_id
        where s.trust_id = %s and e.source_proven and not e.conflicted and e.payload @> %s
        """,
        (host, trust.id, Jsonb(identity)),
    ).fetchall()
    if len(actions) != 1:
        return None
    return _matching(conn, trust, replace(scope, action=tuple(actions[0][0])))


def correct(conn: Connection, case_id: int, label_id: int) -> None:
    """A review correction suspends the matching current rule in the label transaction."""
    try:
        host, execution, trust, _, fields = _trusted_case(conn, case_id, lock=True)
        if _github(execution):
            rule = _github_correction(conn, case_id, host, trust, execution, fields)
        else:
            rule = _matching(conn, trust, _resolve(execution))
    except ValueError:
        return
    if rule is None or rule.status == 'revoked':
        return
    scope = replace(execution, action=tuple(rule.action))
    state = State(
        'suspended',
        _now(conn),
        tuple(rule.worktrees),
        generation=rule.generation,
        reason='adverse review correction',
        evidence_id=f'case {case_id}, label {label_id}',
    )
    _write(conn, host, trust, scope, state, rule)
