"""Local decision review and append-only labels."""

import hashlib
import json
import random
from collections import Counter
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from psycopg import Connection
from psycopg.rows import dict_row

from brain_dongle import approval_rules, decision_advice, decision_extract

DELEGATION_CHOICES = ('allow', 'ask')
ADVICE_CHOICES = {'evidence': decision_advice.EVIDENCE_CHOICES, 'merges': tuple(decision_advice.RELATIONSHIPS)}
ADVICE_FIELDS = (
    'episode_id',
    'lesson_id',
    'result_lesson_id',
    'nearby_lesson_id',
    'nearby_lesson_ids',
    'unavailable_nearby',
    'actual',
    'prediction',
    'comparison',
)
AUDIT_CONFIDENCE = 0.95
CLICK_ANSWERS = ('yes', 'no')
ROUTES = ('allow', 'ask', 'abstain', 'error')
SOURCES = ('review', 'human_click', 'inferred')

_CASES = """
    select c.id, c.kind, c.created_at, coalesce(r.evidence, c.evidence) as evidence,
           r.id as case_revision_id, e.host, e.id as event_id,
           p.id as prediction_id, p.model, p.probabilities, p.route, p.error, v.version as policy_version,
           (select l.answer from current_decision_labels l where l.case_id = c.id and l.source = 'review') as label,
           (select l.answer from current_decision_labels l where l.case_id = c.id and l.source = 'human_click') as click,
           (select l.answer from current_decision_labels l where l.case_id = c.id and l.source = 'inferred') as inferred
    from decision_cases c join decision_events e on e.id = c.event_id
    left join lateral (
        select id, evidence from decision_case_revisions
        where case_id = c.id order by evidence_through desc, id desc limit 1
    ) r on true
    left join decision_predictions p on p.case_id = c.id
    left join decision_policies v on v.id = p.policy_id
    where (%s::bigint[] is null or c.id = any(%s::bigint[]))
      and (%s::bigint is null or c.created_at >= now() - %s * interval '1 day')
    order by c.id
"""


class ReviewError(ValueError):
    """An expected review or label error safe to report on the CLI."""


@dataclass(frozen=True)
class Case:
    row: dict[str, Any]

    @property
    def id(self) -> int:
        return self.row['id']

    @property
    def evidence(self) -> dict[str, Any]:
        evidence = self.row['evidence']
        return evidence if isinstance(evidence, dict) else {}

    @property
    def choices(self) -> tuple[str, ...]:
        if self.coding:
            return tuple(option['id'] for option in self.evidence.get('options', []))
        kind = self.row['kind']
        return DELEGATION_CHOICES if kind == 'approval' else ADVICE_CHOICES.get(kind, ())

    @property
    def advisory(self) -> bool:
        return self.row['kind'] in ADVICE_CHOICES

    @property
    def coding(self) -> bool:
        return self.row['kind'] == decision_extract.KIND

    @property
    def probability(self) -> float | None:
        probabilities = self.row['probabilities']
        if self.row['error'] or not isinstance(probabilities, dict):
            return None
        if self.coding:
            choice = probabilities.get('choice', {})
            return choice.get('probabilities', {}).get(choice.get('choice'))
        delegate = probabilities.get('delegate')
        score = delegate.get('noul') if isinstance(delegate, dict) else None
        return (
            float(score) if isinstance(score, int | float) and not isinstance(score, bool) and 0 <= score <= 1 else None
        )

    @property
    def prediction(self) -> str | None:
        if self.coding:
            choice = (self.row['probabilities'] or {}).get('choice', {}).get('choice')
            return choice if choice in self.choices else None
        if self.advisory:
            answer = self.evidence.get('prediction')
            return answer if answer in self.choices else None
        score = self.probability
        if score is None or score == 0.5 or not self.choices:
            return None
        return 'allow' if score > 0.5 else 'ask'

    @property
    def label(self) -> str | None:
        answer = self.row['label']
        return answer if answer in self.choices else None

    @property
    def outcome(self) -> dict[str, str | None]:
        click, inferred = self.row['click'], self.row['inferred']
        return {
            'automatic': 'allow' if self.row['route'] == 'allow' else None,
            'human': click if click in CLICK_ANSWERS else None,
            'inferred': inferred if inferred in CLICK_ANSWERS else None,
        }

    @property
    def queue(self) -> str | None:
        if self.advisory:
            return self.row['kind'] if self.evidence.get('comparison') == 'disagreement' else None
        if not self.choices:
            return None
        outcome = self.outcome
        if outcome['automatic'] and (self.label == 'ask' or outcome['human'] == 'no'):
            return 'false-approvals'
        if self.label and self.prediction and self.label != self.prediction:
            return 'disputes'
        if self.label:
            return None
        score = self.probability
        if outcome['automatic'] and not outcome['human'] and score is not None and score >= AUDIT_CONFIDENCE:
            return 'audit'
        return 'uncertain'

    @property
    def group_key(self) -> tuple[str, str, str, str] | int:
        command, cwd = self.evidence.get('command'), self.evidence.get('cwd')
        if isinstance(command, str) and command and isinstance(cwd, str) and cwd:
            return self.row['host'], self.row['kind'], cwd, command
        return self.id

    def public(self) -> dict[str, Any]:
        if self.advisory:
            return {
                'id': self.id,
                'kind': self.row['kind'],
                'created_at': self.row['created_at'].isoformat(),
                'choices': self.choices,
                'label': self.label,
                'model': self.row['model'],
                'policy_version': self.row['policy_version'],
                'error': self.row['error'] is not None,
                **{key: self.evidence[key] for key in ADVICE_FIELDS if key in self.evidence},
            }
        command = self.evidence.get('command')
        # Joint review exposes only the presence of command text and whether it spans lines.
        command_summary = None
        if isinstance(command, str):
            command_summary = '[redacted]\n[redacted]' if '\n' in command else '[redacted]'
        route = self.row['route']
        return {
            'id': self.id,
            'kind': self.row['kind'] if self.choices else 'other',
            'created_at': self.row['created_at'].isoformat(),
            'command': command_summary,
            'choices': self.choices,
            'label': self.label,
            'prediction': self.prediction,
            'probability': self.probability,
            'route': route if route in ROUTES else None,
            'outcome': self.outcome,
            'error': self.row['error'] is not None,
        }


def cases(conn: Connection, *, ids: list[int] | None = None, days: int | None = None) -> list[Case]:
    with conn.cursor(row_factory=dict_row) as cur:
        return [Case(row) for row in cur.execute(_CASES, (ids, ids, days, days)).fetchall()]


def get_case(conn: Connection, case_id: int) -> Case:
    found = cases(conn, ids=[case_id])
    if not found:
        raise ReviewError('unknown case')
    return found[0]


def group_ids(items: list[Case]) -> dict[tuple[str, str, str, str] | int, list[int]]:
    groups: dict[tuple[str, str, str, str] | int, list[int]] = {}
    for case in items:
        groups.setdefault(case.group_key, []).append(case.id)
    return groups


def select_queue(items: list[Case], queue: str | None, limit: int) -> list[Case]:
    groups: dict[str, list[Case]] = {}
    for case in items:
        if (name := case.queue) is not None:
            groups.setdefault(name, []).append(case)
    audit = groups.get('audit', [])
    if queue in ADVICE_CHOICES:
        return groups.get(queue, [])[:limit]
    if queue == 'audit':
        return random.sample(audit, min(limit, len(audit)))
    ordered: list[Case] = []
    for name in ('false-approvals',) if queue else ('false-approvals', 'disputes', 'uncertain'):
        entries = groups.get(name, [])
        related = group_ids(entries)
        ordered.extend(sorted(entries, key=lambda case: related[case.group_key][0]))
    if queue is None and len(ordered) < limit and audit:
        ordered.extend(random.sample(audit, 1))
    return ordered[:limit]


def status(items: list[Case], days: int) -> dict[str, Any]:
    labeled = [case for case in items if case.label is not None]
    scored = [case for case in labeled if not case.advisory and case.prediction is not None]
    correct = sum(case.label == case.prediction for case in scored)
    queues = Counter(case.queue for case in items)
    return {
        'days': days,
        'total': len(items),
        'by_kind': dict(Counter(case.row['kind'] if case.choices else 'other' for case in items)),
        'labeled': len(labeled),
        'unknown': len(items) - len(labeled),
        'scored': len(scored),
        'correct': correct,
        'accuracy': correct / len(scored) if scored else None,
        'excluded': len(labeled) - len(scored),
        'errors': sum(case.row['error'] is not None for case in items),
        'queues': {
            queue: queues[queue] for queue in ('false-approvals', 'disputes', 'uncertain', 'audit', *ADVICE_CHOICES)
        },
    }


def _suggestions(items: list[Case]) -> dict[str, tuple[list[int], str]]:
    groups: dict[str, list[int]] = {}
    changes: dict[str, str] = {}
    for case in items:
        if case.label is None or case.advisory:
            continue
        if case.outcome['automatic'] and case.label == 'ask':
            key = (case.group_key, 'false approval')
            text = (
                'Add a prompt instruction to ask the human for this action under the conditions in these cases. '
                'Replay the cases before activating the change.'
            )
        elif case.prediction is not None and case.prediction != case.label:
            if case.coding:
                state = case.evidence.get('state', {})
                key = (
                    case.evidence.get('scope', {}),
                    case.evidence.get('category'),
                    state.get('question'),
                    case.evidence.get('options'),
                    case.label,
                )
                scope = key[0]
                if isinstance(scope, dict):
                    key = ({k: v for k, v in scope.items() if k != 'session'}, *key[1:])
                text = f'Clarify when the reviewed choice (option {case.label}) applies in this project.'
            else:
                key = (case.group_key, case.label)
                text = f'Clarify when to choose "{case.label}" for this action and test the change by replay.'
        else:
            continue
        fingerprint = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
        groups.setdefault(fingerprint, []).append(case.id)
        changes[fingerprint] = text
    return {key: (ids, changes[key]) for key, ids in groups.items() if len(ids) >= 3}


def update_policy_queue(conn: Connection, *, limit: int | None) -> int:
    """Record current repeat misses and one random sample of unreviewed grants."""
    items = cases(conn, days=30)
    suggestions = _suggestions(items)
    changed = conn.execute(
        'delete from decision_policy_suggestions where not (fingerprint = any(%s))', (list(suggestions),)
    ).rowcount
    for key, (ids, suggestion) in suggestions.items():
        changed += conn.execute(
            """
            insert into decision_policy_suggestions (fingerprint, case_ids, suggestion)
            values (%s, %s, %s)
            on conflict (fingerprint) do update set case_ids = excluded.case_ids, suggestion = excluded.suggestion
            where (decision_policy_suggestions.case_ids, decision_policy_suggestions.suggestion)
                is distinct from (excluded.case_ids, excluded.suggestion)
            """,
            (key, ids, suggestion),
        ).rowcount
    pool = [case.id for case in items if case.queue == 'audit']
    row = conn.execute('select pool, sample from decision_night_audit').fetchone()
    if pool == (row[0] if row else []):
        return changed
    sample_size = min(limit if limit is not None else 5, 5, (len(pool) + 9) // 10)
    sampled = sorted(random.sample(pool, sample_size))
    conn.execute(
        'insert into decision_night_audit (pool, sample) values (%s, %s)'
        ' on conflict (singleton) do update set pool = excluded.pool, sample = excluded.sample',
        (pool, sampled),
    )
    return changed + len(set(sampled).symmetric_difference(row[1] if row else []))


def policy_queue(conn: Connection, limit: int) -> list[dict[str, Any]]:
    rows = conn.execute(
        'select fingerprint, case_ids, suggestion from decision_policy_suggestions order by case_ids',
    ).fetchall()
    sampled = conn.execute('select sample from decision_night_audit').fetchone()
    related_ids = sorted({case_id for _, ids, _ in rows for case_id in ids} | set(sampled[0] if sampled else []))
    related = cases(conn, ids=related_ids)
    current = _suggestions(related)
    out = [
        {'kind': 'policy-suggestion', 'case_ids': current[key][0], 'suggestion': suggestion}
        for key, _, suggestion in rows
        if key in current
    ]
    audit_ids = set(sampled[0]) if sampled else set()
    out.extend({**case.public(), 'kind': 'audit'} for case in related if case.id in audit_ids and case.queue == 'audit')
    return out[:limit]


def history(conn: Connection, case_id: int) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            select l.id, l.source, l.answer, l.reason, l.created_at, l.prior_id,
                   l.case_revision_id, l.verified_reply_id, l.shareable,
                   exists (select 1 from decision_labels next where next.prior_id = l.id) as superseded
            from decision_labels l where l.case_id = %s order by l.id
            """,
            (case_id,),
        ).fetchall()


def public_revision(case: Case, revision: dict[str, Any]) -> dict[str, Any]:
    source, answer = revision['source'], revision['answer']
    choices = case.choices if source == 'review' else CLICK_ANSWERS
    return {
        'id': revision['id'],
        'source': source if source in SOURCES else None,
        'answer': answer if answer in choices else None,
        'has_reason': revision['reason'] is not None,
        'created_at': revision['created_at'].isoformat(),
        'prior_id': revision['prior_id'],
        'superseded': revision['superseded'],
    }


def case_review(conn: Connection, case: Case) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        row = cur.execute(
            """
            select id, answer, case_revision_id, verified_reply_id, shareable
            from current_decision_labels where case_id = %s and source = 'review'
            """,
            (case.id,),
        ).fetchone()
    if row is not None and row['case_revision_id'] != case.row['case_revision_id']:
        row.update(shareable=False, verified_reply_id=None)
    return row


def append_label(
    conn: Connection,
    case_id: int,
    answer: str,
    reason: str | None = None,
    *,
    general: bool = False,
    verified_reply_id: str | None = None,
) -> int:
    with conn.transaction():
        # Serialize corrections, including concurrent attempts to add the first revision.
        if conn.execute('select id from decision_cases where id = %s for update', (case_id,)).fetchone() is None:
            raise ReviewError('unknown case')
        case = get_case(conn, case_id)
        if answer not in case.choices:
            raise ReviewError('invalid answer; choose ' + (' or '.join(case.choices) or 'a case with review choices'))
        if (general or verified_reply_id is not None) and not case.coding:
            raise ReviewError('general coding review and verified replies require a coding case')
        if verified_reply_id is not None:
            outcome = case.evidence['outcome']
            if (
                not outcome['target_eligible']
                or outcome['evidence_id'] != verified_reply_id
                or decision_extract.linked_reply(conn, case.evidence) is None
            ):
                raise ReviewError('reply must identify eligible human evidence linked to this case')
        case_revision = case.row['case_revision_id']
        latest = conn.execute(
            'select id, answer, reason, case_revision_id, verified_reply_id, shareable '
            "from current_decision_labels where case_id = %s and source = 'review'",
            (case_id,),
        ).fetchone()
        if latest is not None and latest[1:] == (answer, reason, case_revision, verified_reply_id, general):
            return latest[0]
        row = conn.execute(
            """
            insert into decision_labels
                (case_id, source, answer, reason, prior_id, case_revision_id, verified_reply_id, shareable)
            values (%s, 'review', %s, %s, %s, %s, %s, %s) returning id
            """,
            (case_id, answer, reason, latest[0] if latest else None, case_revision, verified_reply_id, general),
        ).fetchone()
        assert row is not None
        prior_answer = latest[1] if latest else case.outcome['automatic']
        if case.row['kind'] == 'approval' and answer == 'ask' and prior_answer == 'allow':
            approval_rules.correct(conn, case_id, row[0])
        return row[0]


@dataclass(frozen=True)
class Review:
    id: UUID
    case_ids: list[int]
    next_id: int | None


def start_review(conn: Connection, items: list[Case]) -> Review:
    ids = [case.id for case in items]
    review = Review(uuid4(), ids, ids[0] if ids else None)
    conn.execute(
        """
        insert into decision_review_state (review_id, case_ids, next_case_id) values (%s, %s, %s)
        on conflict (singleton) do update set review_id = excluded.review_id,
            case_ids = excluded.case_ids, next_case_id = excluded.next_case_id
        """,
        (review.id, review.case_ids, review.next_id),
    )
    return review


def resume_review(conn: Connection) -> Review:
    row = conn.execute('select review_id, case_ids, next_case_id from decision_review_state').fetchone()
    if row is None:
        raise ReviewError('no saved review')
    return Review(*row)


def advance(conn: Connection, review: Review, current: int, following: int | None) -> None:
    result = conn.execute(
        'update decision_review_state set next_case_id = %s where review_id = %s and next_case_id = %s',
        (following, review.id, current),
    )
    if result.rowcount != 1:
        raise ReviewError('review changed in another session; use --resume')
