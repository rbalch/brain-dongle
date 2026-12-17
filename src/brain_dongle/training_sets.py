"""Freeze and verify private datasets from reviewed coding evidence."""

import hashlib
import json
import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from brain_dongle import decision_extract, episodes

SPLITS = ('train', 'validation', 'test')
VERSION = 1
# Check only material being considered for export. The explicit general review
# covers private facts that cannot be identified by their syntax.
_CREDENTIAL = re.compile(
    r'\bbearer\s+[^\s"\x27,;]{6,}|-----BEGIN [A-Z ]*PRIVATE KEY-----'
    r'|\b(?:gh[pousr]_|github_pat_|xox[baprs]-|sk-(?:proj-)?)[A-Za-z0-9_-]{12,}'
    r'|\b(?:password|api[_ -]?key|access[_ -]?token|client[_ -]?secret|secret)'
    r'\s*[:=]\s*["\x27]?[^\s"\x27,;]{8,}'
    r'|[a-z][a-z0-9+.-]*://[^\s/:]+:[^\s/@]+@',
    re.IGNORECASE,
)
_CASES = """
    select c.id, e.host, c.evidence as original, r.id as revision_id, r.evidence,
           r.fingerprint, l.id as label_id, l.answer, l.case_revision_id, l.verified_reply_id,
           l.shareable, l.prior_id
    from decision_cases c join decision_events e on e.id = c.event_id
    left join lateral (
        select id, evidence, fingerprint from decision_case_revisions
        where case_id = c.id order by evidence_through desc, id desc limit 1
    ) r on true
    left join current_decision_labels l on l.case_id = c.id and l.source = 'review'
    where c.kind = 'coding'
    order by c.id
"""

_TURNS = """
    select t.source_turn_id, t.seq, t.role, t.ts, t.text
    from turns t
    join sessions s on s.id = t.session_id
    join file_versions fv on fv.id = t.file_version_id
    join file_versions sv on sv.id = s.file_version_id
    where t.source_turn_id = any(%(ids)s) and not t.interrupted
      and s.source_session_id = %(session)s and s.source = %(tool)s and t.source = s.source
      and fv.source = s.source and sv.source = s.source
      and fv.host = %(host)s and s.host = fv.host and sv.host = s.host and s.cwd = %(cwd)s
      and s.meta->>'client_id' is not distinct from %(client)s
      and (t.raw->>'client_id' is null or t.raw->>'client_id' = s.meta->>'client_id')
    order by t.seq
"""


class TrainingError(ValueError):
    """Failure with safe text for CLI output."""


def encoded(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=True, allow_nan=False, separators=(',', ':')).encode()


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False).encode()).hexdigest()


def _timestamp(value: str) -> datetime:
    stamp = datetime.fromisoformat(value)
    if stamp.utcoffset() is None:
        raise ValueError('timezone missing')
    return stamp.astimezone(UTC)


def _normalize(value: str) -> str:
    return ' '.join(unicodedata.normalize('NFKC', value).casefold().split())


@dataclass(frozen=True)
class Candidate:
    row: dict[str, Any]
    scope: dict[str, Any]
    at: datetime
    turns: list[dict[str, str]]
    question: str
    options: dict[str, str]
    evidence: dict[str, Any]

    @property
    def id(self) -> int:
        return self.row['id']

    @property
    def session(self) -> tuple[str, str, str]:
        return self.scope['host'], self.scope['tool'], self.scope['session']

    @property
    def duplicate(self) -> str:
        return _digest(
            (
                [(turn['role'], _normalize(turn['text'])) for turn in self.turns],
                _normalize(self.question),
                [_normalize(text) for text in self.options.values()],
            )
        )


@dataclass(frozen=True)
class Approved:
    candidate: Candidate
    source_ids: list[str]
    reply: str | None = None
    reply_at: datetime | None = None

    def records(self, group: str) -> tuple[dict, dict | None]:
        item = self.candidate
        decision = {
            'state': {'turns': item.turns},
            'question': item.question,
            'type': 'choice',
            'options': item.options,
            'label': item.row['answer'],
            'group': group,
        }
        chat = None
        if self.reply is not None:
            # Inkling plays Ryan for the target. Preserve who spoke in the
            # verified prefix inside a neutral user message.
            chat = {
                'messages': [
                    {'role': 'user', 'content': encoded({'turns': item.turns}).decode()},
                    {'role': 'assistant', 'content': self.reply},
                ]
            }
        return decision, chat

    def metadata(self, split: str, group: str) -> dict:
        item = self.candidate
        return {
            'case_id': item.id,
            'case_revision_id': item.row['revision_id'],
            'label_id': item.row['label_id'],
            'group': group,
            'split': split,
            'case_time': item.at.isoformat(),
            'source_ids': self.source_ids,
            'verified_reply_id': item.row['verified_reply_id'],
            'label': item.row['answer'],
            'content_hash': _digest((self.records(group), item.row['fingerprint'])),
        }


def _candidate(row: dict) -> Candidate:
    evidence = row['evidence'] or row['original']
    scope = evidence['scope']
    at = _timestamp(evidence['case_time'])
    state = evidence['state']
    turns = state['turns']
    question = state['question']
    listed = evidence['options']
    options = {item['id']: item['text'] for item in listed}
    if (
        scope['host'] != row['host']
        or not all(isinstance(scope[key], str) and scope[key] for key in ('host', 'tool', 'session', 'cwd', 'project'))
        or scope['tool'] not in ('claude', 'codex', 'pi')
        or not isinstance(turns, list)
        or not turns
        or any(
            set(turn) != {'role', 'text'}
            or turn['role'] not in ('user', 'assistant')
            or not isinstance(turn['text'], str)
            or not turn['text'].strip()
            for turn in turns
        )
        or turns[0]['role'] != 'user'
        or turns[-1]['role'] != 'assistant'
        or not isinstance(question, str)
        or not question.strip()
        or question not in turns[-1]['text']
        or not 2 <= len(options) == len(listed) <= 256
        or any(not isinstance(text, str) or not text.strip() for text in options.values())
        or list(options) != [str(i) for i in range(1, len(options) + 1)]
    ):
        raise TrainingError('invalid-evidence')
    offer = turns[-1]['text']
    for option in options.values():
        _, found, offer = offer.partition(option)
        if not found:
            raise TrainingError('invalid-evidence')
    return Candidate(row, scope, at, turns, question, options, evidence)


def _safe_text(scope: dict, texts: list[str]) -> None:
    # Scope fields themselves are never rendered. Also exclude an in-text
    # reference to the reviewed project or its checkout.
    private = {_normalize(scope[key]) for key in ('project', 'cwd', 'host', 'session')}
    private.update(_normalize(PurePath(scope[key]).name) for key in ('project', 'cwd'))
    for text in texts:
        folded = _normalize(text)
        if _CREDENTIAL.search(folded):
            raise TrainingError('secret')
        if any(len(value) >= 3 and re.search(r'(?<!\w)' + re.escape(value) + r'(?!\w)', folded) for value in private):
            raise TrainingError('private-scope')


def _source_ids(conn: Connection, item: Candidate) -> tuple[list[str], int]:
    refs = item.evidence['source_ids']
    ids = [ref['id'] for ref in refs]
    if len(ids) != len(item.turns) or not all(isinstance(key, str) and key for key in ids) or len(set(ids)) != len(ids):
        raise TrainingError('missing-evidence')
    _safe_text(item.scope, ids)
    found = conn.execute(_TURNS, {**item.scope, 'ids': ids}).fetchall()
    if [row[0] for row in found] != ids:
        raise TrainingError('missing-evidence')
    _safe_text(item.scope, [row[4] for row in found if isinstance(row[4], str)])
    last_at = None
    for ref, turn, (_, _, role, at, raw) in zip(refs, item.turns, found, strict=True):
        if at is not None and at > item.at:
            raise TrainingError('future-input')
        text = episodes.is_ask(raw) if role == 'user' else (raw or '').strip()
        if (
            at is None
            or at != _timestamp(ref['at'])
            or (last_at is not None and at < last_at)
            or role != turn['role']
            or role != ref['role']
            or text != turn['text']
        ):
            raise TrainingError('changed-evidence')
        last_at = at
    if last_at != item.at:
        raise TrainingError('changed-evidence')
    return ids, found[-1][1]


def _approved(
    conn: Connection,
    item: Candidate,
    cutoff: datetime,
    frozen: dict | None = None,
) -> Approved:
    row = item.row
    if row['label_id'] is None:
        raise TrainingError('unreviewed')
    if not row['shareable']:
        raise TrainingError('sharing-withdrawn' if row['prior_id'] is not None else 'unreviewed')
    if row['case_revision_id'] != row['revision_id'] or (
        frozen is not None and frozen['case_revision_id'] != row['revision_id']
    ):
        raise TrainingError('stale-evidence')
    if frozen is not None and frozen['label_id'] != row['label_id']:
        raise TrainingError('stale-label')
    if item.scope['client'] is not None:
        raise TrainingError('private-scope')
    if row['answer'] not in item.options:
        raise TrainingError('unreviewed')
    _safe_text(item.scope, [turn['text'] for turn in item.turns] + [item.question, *item.options.values()])
    ids, last_seq = _source_ids(conn, item)
    if _digest(item.evidence) != row['fingerprint']:
        raise TrainingError('changed-evidence')
    reply_id = row['verified_reply_id']
    if reply_id is None:
        return Approved(item, ids)
    outcome = item.evidence['outcome']
    if outcome['target_eligible'] is not True or outcome['evidence_id'] != reply_id or reply_id in ids:
        raise TrainingError('unverified-reply')
    reply_at = _timestamp(outcome['at'])
    if not item.at < reply_at < cutoff:
        raise TrainingError('future-reply')
    outcome_option = outcome.get('option')
    if outcome['kind'] == 'explicit' and outcome_option != row['answer']:
        raise TrainingError('unverified-reply')
    _safe_text(item.scope, [reply_id])
    found = conn.execute(_TURNS, {**item.scope, 'ids': [reply_id]}).fetchall()
    if len(found) != 1 or found[0][1] <= last_seq:
        raise TrainingError('missing-evidence')
    raw = found[0][4]
    if isinstance(raw, str):
        _safe_text(item.scope, [raw])
    reply = decision_extract.linked_reply(conn, item.evidence)
    if reply is None or decision_extract.PLAIN_APPROVAL.fullmatch(re.sub(r'[^\w ]', ' ', _normalize(reply))):
        raise TrainingError('unverified-reply')
    return Approved(item, ids, reply, reply_at)


def _case_rows(conn: Connection) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(_CASES).fetchall()


def _candidates(conn: Connection, cutoff: datetime) -> tuple[dict[int, Candidate], dict[int, str]]:
    candidates = {}
    exclusions = {}
    for row in _case_rows(conn):
        try:
            item = _candidate(row)
            if item.at < cutoff:
                candidates[item.id] = item
        except (KeyError, ValueError, AttributeError, TypeError):
            exclusions[row['id']] = 'invalid-evidence'
    return candidates, exclusions


def _groups(candidates: dict[int, Candidate]) -> list[list[Candidate]]:
    # Follow both relations transitively even through a case that cannot be
    # exported. A private or unlabeled case can still connect two examples.
    roots: dict[int, int] = {}
    sessions: dict[tuple[str, str, str], int] = {}
    duplicates: dict[str, int] = {}

    def root(case_id: int) -> int:
        while case_id in roots:
            parent = roots[case_id]
            if parent in roots:
                roots[case_id] = roots[parent]
            case_id = parent
        return case_id

    for item in candidates.values():
        for prior in (sessions.setdefault(item.session, item.id), duplicates.setdefault(item.duplicate, item.id)):
            left, right = sorted((root(prior), root(item.id)))
            if left != right:
                roots[right] = left
    groups = defaultdict(list)
    for item in candidates.values():
        groups[root(item.id)].append(item)
    return sorted(groups.values(), key=lambda group: (min(item.at for item in group), group[0].id))


def _periods(starts: list[datetime], cutoff: datetime) -> dict:
    # Use only distinct starts, so identical decision times never straddle a cut.
    n = len(starts)
    validation = test = cutoff
    if n >= 3:
        validation_index = min(max(1, 3 * n // 5), n - 2)
        validation = starts[validation_index]
        test = starts[min(max(4 * n // 5, validation_index + 1), n - 1)]
    elif n == 2:
        validation = starts[1]
    return {
        'train': {'start': None, 'end': validation.isoformat()},
        'validation': {'start': validation.isoformat(), 'end': test.isoformat()},
        'test': {'start': test.isoformat(), 'end': cutoff.isoformat()},
    }


def _split(periods: dict, at: datetime) -> str:
    for split in SPLITS:
        if at < _timestamp(periods[split]['end']):
            return split
    raise TrainingError('outside-cutoff')


def _tuned(conn: Connection) -> set[int]:
    return {
        row[0]
        for row in conn.execute("""
        select (item->>'case_id')::bigint
        from decision_cohorts c cross join jsonb_array_elements(c.cases) item
        where c.name = 'validation' and item->>'case_id' ~ '^[0-9]{1,18}$'
    """)
    }


def _end(item: Candidate, approved: dict[int, Approved]) -> datetime:
    included = approved.get(item.id)
    return included.reply_at if included and included.reply_at is not None else item.at


def build(conn: Connection, cutoff: datetime, *, dry_run: bool = False) -> dict:
    cutoff = cutoff.astimezone(UTC)
    with conn.transaction():
        if not dry_run:
            conn.execute('lock table training_sets in share row exclusive mode')
        _lock_evidence(conn)
        candidates, exclusions = _candidates(conn, cutoff)
        approved = {}
        for item in candidates.values():
            try:
                approved[item.id] = _approved(conn, item, cutoff)
            except TrainingError as exc:
                exclusions[item.id] = str(exc)
            except (KeyError, ValueError, AttributeError, TypeError):
                exclusions[item.id] = 'invalid-evidence'
        groups = [group for group in _groups(candidates) if any(item.id in approved for item in group)]
        periods = _periods(sorted({min(item.at for item in group) for group in groups}), cutoff)
        tuned = _tuned(conn)
        members = []
        for group in groups:
            first = min(item.at for item in group)
            last = max(_end(item, approved) for item in group)
            split = _split(periods, first)
            reason = None
            if split != _split(periods, last):
                reason = 'spanning-splits'
            elif split == 'test' and tuned.intersection(item.id for item in group):
                reason = 'prompt-tuning'
            group_id = _digest([item.id for item in group])
            for item in group:
                if item.id in approved:
                    if reason:
                        exclusions[item.id] = reason
                    else:
                        members.append(approved[item.id].metadata(split, group_id))
        members.sort(key=lambda item: (item['case_time'], item['case_id']))
        counts = Counter(item['split'] for item in members)
        manifest = {
            'version': VERSION,
            'domain': 'code',
            'cutoff': cutoff.isoformat(),
            'boundaries': periods,
            'counts': {key: counts[key] for key in SPLITS},
            'exclusions': [{'case_id': key, 'reason': reason} for key, reason in sorted(exclusions.items())],
        }
        digest = _digest((manifest, members))
        set_id = None if dry_run else _store(conn, cutoff, manifest, digest, members)
        return {**manifest, 'id': set_id, 'manifest_hash': digest}


def _store(conn: Connection, cutoff: datetime, manifest: dict, digest: str, members: list[dict]) -> int:
    existing = conn.execute('select id from training_sets where manifest_hash = %s', (digest,)).fetchone()
    if existing is not None:
        set_id = existing[0]
        saved, saved_examples, _ = load(conn, set_id, verify_header=True)
        if saved != manifest or saved_examples != members:
            raise TrainingError('saved training set failed its manifest-hash check')
        return set_id
    row = conn.execute(
        "insert into training_sets (domain, cutoff, manifest_hash, manifest) values ('code', %s, %s, %s) returning id",
        (cutoff, digest, Jsonb(manifest)),
    ).fetchone()
    assert row is not None
    set_id = row[0]
    with conn.cursor() as cur:
        cur.executemany(
            """
            insert into training_examples
                (set_id, case_id, label_id, case_revision_id, split, group_id, case_time,
                 source_ids, label, verified_reply_id, content_hash)
            values (%(set_id)s, %(case_id)s, %(label_id)s, %(case_revision_id)s, %(split)s, %(group)s, %(case_time)s,
                    %(source_ids)s, %(label)s, %(verified_reply_id)s, %(content_hash)s)
        """,
            [{**item, 'set_id': set_id} for item in members],
        )
    return set_id


def _lock_evidence(conn: Connection) -> None:
    conn.execute("""
        lock table decision_cases, decision_case_revisions, decision_labels,
                   file_versions, sessions, turns, decision_cohorts in share mode
    """)


def listing(conn: Connection) -> list[dict]:
    return [
        {**manifest, 'id': set_id, 'manifest_hash': digest}
        for set_id, manifest, digest in conn.execute(
            'select id, manifest, manifest_hash from training_sets order by id desc'
        )
    ]


def load(conn: Connection, set_id: int, *, verify_header: bool = False) -> tuple[dict, list[dict], str]:
    row = conn.execute(
        'select domain, cutoff, manifest, manifest_hash from training_sets where id = %s', (set_id,)
    ).fetchone()
    if row is None:
        raise TrainingError('unknown training set')
    domain, cutoff, manifest, digest = row
    if verify_header and (
        manifest.get('domain') != domain or manifest.get('cutoff') != cutoff.astimezone(UTC).isoformat()
    ):
        raise TrainingError('manifest-hash')
    with conn.cursor(row_factory=dict_row) as cur:
        members = cur.execute(
            """
            select case_id, label_id, case_revision_id, split, group_id as "group", case_time,
                   source_ids, label, verified_reply_id, content_hash
            from training_examples where set_id = %s order by case_time, case_id
        """,
            (set_id,),
        ).fetchall()
    for member in members:
        member['case_time'] = member['case_time'].astimezone(UTC).isoformat()
    return manifest, members, digest


def _verified_case(
    conn: Connection,
    member: dict,
    candidates: dict[int, Candidate],
    cutoff: datetime,
) -> Approved:
    item = candidates.get(member['case_id'])
    if item is None:
        raise TrainingError('missing-evidence')
    try:
        approved = _approved(conn, item, cutoff, member)
    except TrainingError:
        raise
    except (KeyError, ValueError, AttributeError, TypeError) as exc:
        raise TrainingError('invalid-evidence') from exc
    if approved.metadata(member['split'], member['group']) != member:
        raise TrainingError('content-hash')
    return approved


def _verify_groups(groups: list[list[Candidate]], verified: dict, periods: dict, tuned: set[int]) -> None:
    seen = set()
    for group in groups:
        members = [verified[item.id] for item in group if item.id in verified]
        ids = {member['group'] for member, _ in members}
        if len(ids) > 1 or (ids and next(iter(ids)) in seen):
            raise TrainingError('changed-group')
        if not members:
            continue
        [group_id] = ids
        seen.add(group_id)
        split = members[0][0]['split']
        if split == 'test' and tuned.intersection(item.id for item in group):
            raise TrainingError('prompt-tuning')
        approved = {member['case_id']: evidence for member, evidence in members}
        if any(_split(periods, item.at) != split or _split(periods, _end(item, approved)) != split for item in group):
            raise TrainingError('spanning-splits')


def verify(conn: Connection, set_id: int) -> tuple[dict, str, list[tuple[dict, Approved]]]:
    # Export holds this transaction through publication. A label correction or
    # evidence write cannot commit between verification and publication.
    conn.execute('lock table training_sets, training_examples in share mode')
    _lock_evidence(conn)
    manifest, members, digest = load(conn, set_id, verify_header=True)
    splits = defaultdict(set)
    for member in members:
        splits[member['group']].add(member['split'])
    if any(len(group) > 1 for group in splits.values()):
        raise TrainingError('mixed-group')
    cutoff = _timestamp(manifest['cutoff'])
    candidates, _ = _candidates(conn, cutoff)
    verified = {member['case_id']: (member, _verified_case(conn, member, candidates, cutoff)) for member in members}
    if _digest((manifest, members)) != digest or manifest.get('version') != VERSION:
        raise TrainingError('manifest-hash')
    _verify_groups(_groups(candidates), verified, manifest['boundaries'], _tuned(conn))
    return manifest, digest, list(verified.values())


def status(conn: Connection) -> dict:
    sets = listing(conn)
    invalidated = 0
    invalidated_examples = 0
    for saved in sets:
        with conn.transaction():
            try:
                verify(conn, saved['id'])
            except TrainingError:
                invalidated += 1
                # Count examples that no longer stand on their own evidence.
                # A set-level hash or group failure can invalidate a set while
                # every member still has approved evidence.
                manifest, members, _ = load(conn, saved['id'])
                cutoff = _timestamp(manifest['cutoff'])
                candidates, _ = _candidates(conn, cutoff)
                for member in members:
                    try:
                        _verified_case(conn, member, candidates, cutoff)
                    except TrainingError:
                        invalidated_examples += 1
    return {'sets': len(sets), 'invalidated': invalidated, 'invalidated_examples': invalidated_examples}
