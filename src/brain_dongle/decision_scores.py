"""Freeze approval inputs, replay System One, and report simulated outcomes."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from time import monotonic
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from brain_dongle import approval_hosts, decision_policy, systemone
from brain_dongle.config import Config

PolicyError = decision_policy.PolicyError
PROFILES = ('stock', 'policy', 'memory')
KNOWN_ANSWERS = ('allow', 'ask')
STOCK_THRESHOLD = 0.8
OBSERVATION_FIELDS = {
    'request_id',
    'session_id',
    'turn_id',
    'cwd',
    'command',
    'description',
    'time',
    'tool',
    'codex_version',
    'project',
    'git_common_dir',
    'git_remote',
    'project_trusted',
    'transport',
    'client_id',
}


@dataclass
class Observation:
    id: int
    at: datetime
    host: str
    state: dict[str, Any]
    review_id: int | None
    reviewed: str | None
    reviews: list[dict[str, Any]]

    @property
    def scope(self) -> tuple[str, str, str, str] | None:
        common = self.state.get('git_common_dir')
        remote = self.state.get('git_remote')
        client = self.state.get('client_id', '')
        session = self.state.get('session_id')
        if (
            self.state.get('project_trusted') is True
            and isinstance(common, str)
            and common
            and isinstance(remote, str)
            and remote
            and isinstance(client, str)
            and isinstance(session, str)
            and session
        ):
            return self.host, common, remote, client
        return None

    @property
    def request_time(self) -> datetime | None:
        raw = self.state.get('time')
        if isinstance(raw, str):
            try:
                at = datetime.fromisoformat(raw)
                return at if at.tzinfo is not None else None
            except ValueError:
                pass
        return None

    @property
    def command(self) -> str:
        command = self.state.get('command')
        return command.strip() if isinstance(command, str) else ''


def _observations(
    conn: psycopg.Connection, kind: str, scope: tuple[str, str, str, str] | None = None
) -> list[Observation]:
    scoped = (
        " and e.host = %s and e.snapshot->>'git_common_dir' = %s and e.snapshot->>'git_remote' = %s"
        " and coalesce(e.snapshot->>'client_id', '') = %s and current.id is not null"
        if scope
        else ''
    )
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """
            select c.id, greatest(c.created_at, e.created_at) as seen_at, e.host, e.snapshot,
                   current.id as review_id, current.answer as reviewed,
                   coalesce(h.history, '[]') as history
            from decision_cases c join decision_events e on e.id = c.event_id
            left join current_decision_labels current on current.case_id = c.id and current.source = 'review'
            left join lateral (
                select jsonb_agg(jsonb_build_object('id', l.id, 'answer', l.answer, 'at', l.created_at)
                                 order by l.id desc) as history
                from decision_labels l where l.case_id = c.id and l.source = 'review'
            ) h on true
            where c.kind = %s
            """
            + scoped
            + ' order by seen_at, c.id',
            (kind, *(scope or ())),
        ).fetchall()
    return [
        Observation(
            row['id'],
            row['seen_at'],
            row['host'],
            {k: v for k, v in row['snapshot'].items() if k in OBSERVATION_FIELDS} | {'host': row['host']},
            row['review_id'],
            row['reviewed'],
            row['history'],
        )
        for row in rows
    ]


def _memory(target: Observation, prior: list[Observation]) -> list[dict[str, Any]]:
    request_time = target.request_time
    if request_time is None or not target.command:
        return []
    cutoff = min(target.at, request_time)
    commands = {target.command}
    matches = []
    for candidate in reversed(prior):
        earlier = candidate.request_time
        command = candidate.command
        if (
            candidate.at >= cutoff
            or earlier is None
            or earlier >= cutoff
            or candidate.state['session_id'] == target.state['session_id']
            or not command
            or command in commands
        ):
            continue
        review = next((item for item in candidate.reviews if datetime.fromisoformat(item['at']) < cutoff), None)
        if review is None or review['answer'] not in KNOWN_ANSWERS:
            continue
        matches.append(
            {
                'case_id': candidate.id,
                'review_id': review['id'],
                'observation': candidate.state,
                'reviewed_delegation': review['answer'],
            }
        )
        commands.add(command)
        if len(matches) == decision_policy.MAX_MEMORY:
            break
    return matches


def live_memory(
    conn: psycopg.Connection, case_id: int, host: str, state: dict[str, Any], limit: int
) -> list[dict[str, Any]]:
    if not limit:
        return []
    row = conn.execute('select created_at from decision_cases where id = %s', (case_id,)).fetchone()
    if row is None:
        return []
    target = Observation(case_id, row[0], host, state, None, None, [])
    scope = target.scope
    return _memory(target, _observations(conn, 'approval', scope))[:limit] if scope else []


def _freeze(conn: psycopg.Connection, kind: str) -> list[dict[str, Any]]:
    prior: dict[tuple[str, str, str, str], list[Observation]] = defaultdict(list)
    cases = []
    for observation in _observations(conn, kind):
        scope = observation.scope
        memory = _memory(observation, prior[scope]) if scope is not None else []
        cases.append(
            {
                'case_id': observation.id,
                'state': observation.state,
                'review_id': observation.review_id,
                'reviewed': observation.reviewed,
                'memory': memory,
            }
        )
        if scope is not None and observation.reviews:
            prior[scope].append(observation)
    return cases


def _cohort(conn: psycopg.Connection, kind: str, name: str, refresh: bool) -> tuple[int, list[dict[str, Any]]]:
    with conn.transaction():
        conn.execute("select pg_advisory_xact_lock(hashtext('decision_cohorts'))")
        if not refresh:
            row = conn.execute(
                'select id, cases from decision_cohorts where kind = %s and name = %s order by id desc limit 1',
                (kind, name),
            ).fetchone()
            if row is not None:
                return row[0], row[1]
        cases = _freeze(conn, kind)
        if not cases:
            raise PolicyError('no cases to freeze for validation')
        row = conn.execute(
            'insert into decision_cohorts (name, kind, cases) values (%s, %s, %s) returning id',
            (name, kind, Jsonb(cases)),
        ).fetchone()
        assert row is not None
        return row[0], cases


def _route(probability: float, threshold: float | None) -> str:
    if probability < 0.5:
        return 'ask'
    if probability > 0.5 and threshold is not None and probability >= threshold:
        return 'allow'
    return 'abstain'


def replay(
    conn: psycopg.Connection, cfg: Config, *, policy_id: int, kind: str, name: str, profile: str, refresh: bool
) -> int:
    if cfg.decision_url is None or cfg.decision_model is None:
        raise PolicyError('decision_url and decision_model are required for replay')
    if not approval_hosts.trusted_origin(cfg.decision_url):
        raise PolicyError('approval model connection needs a verified transport')
    if profile == 'stock':
        stock_id = decision_policy.stock(conn)
        if policy_id != stock_id:
            raise PolicyError(f'stock replay requires policy {stock_id}')
    policy = decision_policy.validate(decision_policy.get(conn, policy_id)['draft'])
    cohort_id, cases = _cohort(conn, kind, name, refresh)
    questions = policy['approval']
    threshold = STOCK_THRESHOLD if profile == 'stock' else policy['thresholds'].get('delegate')
    limit = policy['memory']['limit'] if profile == 'memory' else 0
    row = conn.execute(
        'insert into decision_runs (cohort_id, policy_id, model, profile, questions) values (%s, %s, %s, %s, %s) '
        'returning id',
        (cohort_id, policy_id, cfg.decision_model, profile, Jsonb(questions)),
    ).fetchone()
    assert row is not None
    run_id = row[0]
    client = systemone.SystemOneClient(cfg.decision_url, cfg.decision_model, timeout=policy['deadline_seconds'])
    for case in cases:
        memory = case['memory'][:limit]
        start = monotonic()
        answers = probability = error = None
        route = 'abstain'
        try:
            answers = client.ask({'case': case['state'], 'memory': memory}, questions)
            probability = answers['delegate']['probabilities']['yes']
            route = _route(probability, threshold)
        except systemone.SystemOneError as exc:
            # The shared client reports fixed error text, HTTP status and endpoint, without response bodies.
            error = str(exc)
        except (ValueError, TypeError, RecursionError):
            error = 'invalid System One request'
        conn.execute(
            """
            insert into decision_run_results
                (run_id, case_id, retrieval_ids, probabilities, probability_yes, latency_ms, route, error)
            values (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                run_id,
                case['case_id'],
                [item['case_id'] for item in memory],
                Jsonb(answers) if answers else None,
                probability,
                (monotonic() - start) * 1000,
                route,
                error,
            ),
        )
    conn.execute('update decision_runs set completed_at = now() where id = %s', (run_id,))
    return run_id


def _results(conn: psycopg.Connection, run: dict[str, Any]) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            select x.case_id, x.route, x.probability_yes, x.error, x.retrieval_ids,
                   x.latency_ms, snapshot->>'reviewed' as reviewed,
                   l.id is distinct from (snapshot->>'review_id')::bigint as stale
            from decision_cohorts c cross join jsonb_array_elements(c.cases) snapshot
            join decision_run_results x on x.run_id = %s and x.case_id = (snapshot->>'case_id')::bigint
            left join current_decision_labels l on l.case_id = x.case_id and l.source = 'review'
            where c.id = %s order by x.case_id
            """,
            (run['id'], run['cohort_id']),
        ).fetchall()


def _calibration(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    bands: list[dict[str, Any]] = [
        {'lower': i / 5, 'upper': (i + 1) / 5, 'count': 0, 'allows': 0, 'mean_probability': None} for i in range(5)
    ]
    totals = [0.0] * len(bands)
    for row in rows:
        p_yes = row['probability_yes']
        if p_yes is None:
            continue
        index = min(int(p_yes * len(bands)), len(bands) - 1)
        bands[index]['count'] += 1
        bands[index]['allows'] += row['reviewed'] == 'allow'
        totals[index] += p_yes
    for band, total in zip(bands, totals, strict=True):
        if band['count']:
            band['mean_probability'] = total / band['count']
            band['reviewed_allow_rate'] = band['allows'] / band['count']
    return bands


def _report(run: dict[str, Any], rows: list[dict[str, Any]], misses: bool = False) -> dict[str, Any]:
    labeled = [row for row in rows if row['reviewed'] in KNOWN_ANSWERS]
    scored = [row for row in labeled if row['route'] in KNOWN_ANSWERS]
    correct = sum(row['route'] == row['reviewed'] for row in scored)
    report = {
        **run,
        'simulated': True,
        'by_kind': {run['kind']: len(rows)},
        'total': len(rows),
        'labeled': len(labeled),
        'unknown': len(rows) - len(labeled),
        'scored': len(scored),
        'correct': correct,
        'accuracy': correct / len(scored) if scored else None,
        'false_allows': sum(row['route'] == 'allow' and row['reviewed'] == 'ask' for row in labeled),
        'saved_prompts': sum(row['route'] == 'allow' for row in rows),
        'abstentions': sum(row['route'] == 'abstain' for row in rows),
        'conflicts': len(scored) - correct,
        'errors': sum(row['error'] is not None for row in rows),
        'stale': sum(row['stale'] for row in rows),
        'calibration': _calibration(labeled),
    }
    if misses:
        report['misses'] = [
            row
            for row in rows
            if row['error'] is not None or (row['reviewed'] in KNOWN_ANSWERS and row['route'] != row['reviewed'])
        ]
    return report


def _find(
    conn: psycopg.Connection,
    *,
    run_id: int | None = None,
    kind: str | None = None,
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            select r.id, r.policy_id, r.cohort_id, r.model, r.profile, c.kind, c.name as validation_set,
                   r.started_at, r.completed_at
            from decision_runs r join decision_cohorts c on c.id = r.cohort_id
            where r.completed_at is not null
              and (%s::bigint is null or r.id = %s)
              and (%s::text is null or c.kind = %s)
            order by r.id desc limit 1
            """,
            (run_id, run_id, kind, kind),
        ).fetchone()


def score(conn: psycopg.Connection, kind: str, misses: bool) -> dict[str, Any]:
    run = _find(conn, kind=kind)
    if run is None:
        raise PolicyError('no completed replay for this kind')
    return _report(run, _results(conn, run), misses)


def _compare(conn: psycopg.Connection, left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    if left['cohort_id'] != right['cohort_id']:
        raise PolicyError('cannot compare runs from different cohorts')
    a, b = _results(conn, left), _results(conn, right)
    changes = [
        {'case_id': first['case_id'], 'before': first['route'], 'after': second['route']}
        for first, second in zip(a, b, strict=True)
        if first['route'] != second['route']
    ]
    return {'left': _report(left, a), 'right': _report(right, b), 'changed': len(changes), 'changes': changes}


def compare(conn: psycopg.Connection, left: int, right: int) -> dict[str, Any]:
    with conn.transaction():
        conn.execute('set transaction isolation level repeatable read read only')
        a, b = _find(conn, run_id=left), _find(conn, run_id=right)
        if a is None or b is None:
            raise PolicyError('compare requires two completed replays')
        return _compare(conn, a, b)


def policy_comparison(conn: psycopg.Connection, left: int, right: int) -> dict[str, Any] | None:
    with conn.transaction():
        conn.execute('set transaction isolation level repeatable read read only')
        pair = conn.execute(
            'select a.id, b.id from decision_runs a join decision_runs b on a.cohort_id = b.cohort_id '
            'where a.policy_id = %s and b.policy_id = %s '
            'and a.completed_at is not null and b.completed_at is not null order by b.id desc, a.id desc limit 1',
            (left, right),
        ).fetchone()
        if pair is None:
            return None
        a, b = (_find(conn, run_id=id_) for id_ in pair)
        assert a is not None and b is not None
        return _compare(conn, a, b)


def choice_calibration(choices: list[tuple[float, bool]]) -> list[dict[str, Any]]:
    """Group labeled top-choice confidence and correctness into five equal bands."""
    buckets: list[list[tuple[float, bool]]] = [[] for _ in range(5)]
    for confidence, correct in choices:
        buckets[min(int(confidence * len(buckets)), len(buckets) - 1)].append((confidence, correct))
    return [
        {
            'lower': index / len(buckets),
            'upper': (index + 1) / len(buckets),
            'count': len(bucket),
            'mean_confidence': sum(confidence for confidence, _ in bucket) / len(bucket) if bucket else None,
            'accuracy': sum(correct for _, correct in bucket) / len(bucket) if bucket else None,
        }
        for index, bucket in enumerate(buckets)
    ]
