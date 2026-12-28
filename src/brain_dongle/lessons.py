"""Lessons: what the reflector learned from corrections, merged so a repeat strengthens one lesson."""

from dataclasses import dataclass, field
from typing import Any

import psycopg

from brain_dongle import embed, judge, reflect
from brain_dongle.llm import Chat, LLMError

APPLY_LOCK_CLASS = 0x6C657373
NEAREST_K = 5
WHY_MAX = 300
EMBED_BATCH = 32
ACTIONS = ('new', 'reinforce', 'narrow', 'replace')
OFFERED_STATUSES = ('candidate', 'live')
REPLACEABLE_KINDS = ('fact', 'decision')
PROMOTE_AT = 3
MIN_SESSIONS = 2
MIN_DAYS = 2
GLOBAL_MIN_REPOS = 2

MERGE_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'properties': {
        'action': {'type': 'string', 'enum': list(ACTIONS)},
        'lesson_id': {'type': ['integer', 'null']},
        'new_scope_type': {'type': ['string', 'null'], 'enum': [*reflect.SCOPES, None]},
        'new_scope_value': {'type': ['string', 'null']},
        'why': {'type': 'string'},
    },
    'required': ['action', 'lesson_id', 'new_scope_type', 'new_scope_value', 'why'],
    'additionalProperties': False,
}
MERGE_SYSTEM = (
    'You keep a list of lessons that an AI coding agent should follow for one human. A new lesson was just proposed '
    'from a correction. Decide how it relates to the nearest existing lessons. '
    + reflect._DATA_RULE
    + 'Choose an action. "reinforce": the proposed lesson says the same rule as an existing one (give its lesson_id). '
    '"narrow": the two conflict, and the existing lesson should apply to a smaller scope (give its lesson_id and the '
    'new_scope_type and new_scope_value it should shrink to: new_scope_value is a bare repo name, org name or '
    'language, never a condition; the proposed lesson is then added as its own lesson). '
    '"replace": the proposed lesson is a fact or decision that changed, and the existing one is out of date (give its '
    'lesson_id). "new": none of these, so the proposed lesson stands on its own (lesson_id is null). '
    'Answer with JSON; why is one short sentence.'
)


@dataclass
class Lesson:
    id: int
    kind: str
    rule: str
    scope_type: str
    scope_value: str | None
    status: str
    human_edited: bool
    supersedes_id: int | None


@dataclass
class Applied:
    action: str
    lesson_id: int
    status: str
    nearby: tuple[Lesson, ...] = field(default=(), compare=False, repr=False)
    target: Lesson | None = field(default=None, compare=False, repr=False)


_COLUMNS = 'l.id, l.kind, l.rule, l.scope_type, l.scope_value, l.status, l.human_edited, l.supersedes_id'


def ensure_embedded(conn: psycopg.Connection, embedder: embed.Embedder, model: str) -> None:
    """Embed every lesson whose rule has no vector for `model` yet."""
    have = {r[0] for r in conn.execute('select text_sha256 from embeddings where model = %s', (model,))}
    todo: dict[str, str] = {}
    marks: list[tuple[str, int]] = []
    for lesson_id, rule, current in conn.execute('select id, rule, embed_sha256 from lessons order by id').fetchall():
        sha = embed.text_sha256(rule)
        if current == sha and sha in have:
            continue
        if sha not in have:
            todo[sha] = rule
        marks.append((sha, lesson_id))
    _store_vectors(conn, embedder, model, todo)
    for sha, lesson_id in marks:
        conn.execute('update lessons set embed_sha256 = %s where id = %s', (sha, lesson_id))


def _store_vectors(conn: psycopg.Connection, embedder: embed.Embedder, model: str, texts: dict[str, str]) -> None:
    items = list(texts.items())
    for start in range(0, len(items), EMBED_BATCH):
        chunk = items[start : start + EMBED_BATCH]
        vectors = embedder.embed([text for _, text in chunk])
        for (sha, _), vector in zip(chunk, vectors, strict=True):
            conn.execute(
                'insert into embeddings (text_sha256, model, embedding) values (%s, %s, %s::public.halfvec)'
                ' on conflict do nothing',
                (sha, model, embed.halfvec_literal(vector)),
            )


def nearest(conn: psycopg.Connection, rule_sha: str, model: str, k: int = NEAREST_K) -> list[Lesson]:
    """Lessons of any status, nearest first by cosine distance to the rule with this hash."""
    rows = conn.execute(
        f'select {_COLUMNS} from lessons l join embeddings m on m.text_sha256 = l.embed_sha256 and m.model = %s'
        ' where exists (select 1 from embeddings q where q.text_sha256 = %s and q.model = %s)'
        ' order by m.embedding OPERATOR(public.<=>)'
        ' (select q.embedding from embeddings q where q.text_sha256 = %s and q.model = %s), l.id limit %s',
        (model, rule_sha, model, rule_sha, model, k),
    ).fetchall()
    return [Lesson(*row) for row in rows]


def _scope(scope_type: str, scope_value: str | None) -> str:
    return scope_type if not scope_value else f'{scope_type}:{scope_value}'


_NOT_PLACE = frozenset(':()[]')


def place_value(scope_type: str, value: str | None) -> str | None:
    """The place a scope value names, or None when it is prose. A condition belongs in the rule, not the scope."""
    if not value:
        return None
    if scope_type == 'repo':
        if ':' in value:
            return None
        name = (reflect.repo_name(value) or '').removesuffix('.git')
    elif scope_type in ('org', 'language'):
        name = value.strip()
        if '/' in name:
            return None
        if scope_type == 'language':
            name = name.lower()
    else:
        return None
    if not name or any(c.isspace() or c in _NOT_PLACE for c in name):
        return None
    return name


def _inside(old: Lesson, scope_type: str, name: str) -> bool:
    """A narrow only shrinks: a new place must lie inside the old scope, never beside it."""
    if old.scope_type == 'global' or (old.scope_type == 'language' and scope_type != 'language'):
        return True
    return scope_type == old.scope_type and name.lower() == (old.scope_value or '').strip().lower()


def _narrowed(
    conn: psycopg.Connection, episode_id: int, old: Lesson, scope: tuple[str, str | None] | None
) -> tuple[tuple[str, str | None] | None, str]:
    """The scope a narrow stores, and the event detail. Never prose, and never a place outside the old scope."""
    if scope is None:
        return None, 'scope unchanged'
    name = place_value(scope[0], scope[1])
    if name is None and scope[0] == 'repo':
        row = conn.execute('select project from episodes where id = %s', (episode_id,)).fetchone()
        name = place_value('repo', row[0] if row else None)
    shown = (scope[1] or '')[:80]
    if name is None:
        return None, f'scope unchanged (not a place: {shown})'
    if not _inside(old, scope[0], name):
        return None, f'scope unchanged (not inside {_scope(old.scope_type, old.scope_value)}: {shown})'
    if old.scope_type in ('repo', 'org'):
        return (old.scope_type, old.scope_value), _scope(old.scope_type, old.scope_value)
    return (scope[0], name), f'{scope[0]}:{name}'


@dataclass
class _Proposal:
    """What the merge pass reads of a proposed lesson, whether a reflection or a remembered rule offered it."""

    kind: str
    rule: str
    scope_type: str
    scope_value: str | None
    why: str


def _proposal(r: reflect.Reflection) -> _Proposal:
    assert r.lesson is not None
    return _Proposal(r.kind or '', r.lesson, r.scope_type or 'global', r.scope_value, r.why or '')


def _merge_messages(p: _Proposal, near: list[Lesson]) -> list[dict[str, str]]:
    proposed = f'{p.kind} [{_scope(p.scope_type, p.scope_value)}]\nrule: {p.rule}\nwhy: {p.why}'
    blocks = [reflect._block('proposed', proposed)]
    for found in near:
        head = f'#{found.id} {found.status} {found.kind} [{_scope(found.scope_type, found.scope_value)}]'
        blocks.append(reflect._block('nearest', f'{head}\nrule: {found.rule}'))
    body = 'Proposed lesson:\n' + blocks[0] + '\n\nNearest existing lessons:\n' + '\n\n'.join(blocks[1:])
    return [{'role': 'system', 'content': MERGE_SYSTEM}, {'role': 'user', 'content': body}]


@dataclass
class _Merge:
    action: str
    target: Lesson | None
    scope: tuple[str, str | None] | None
    why: str


def _scope_from(reply: dict[str, Any]) -> tuple[str, str | None] | None:
    """The new scope a merge reply names. Only an explicit `global` is global; a nameless place is invalid."""
    scope_type, value = reply['new_scope_type'], reply['new_scope_value']
    if scope_type is None:
        return None
    if scope_type not in reflect.SCOPES:
        raise LLMError('bad response: invalid merge')
    if scope_type == 'global':
        return 'global', None
    if not isinstance(value, str) or not value.strip():
        raise LLMError('bad response: invalid merge')
    return scope_type, value.strip()


def _ask_merge(chat: Chat, r: _Proposal, near: list[Lesson]) -> _Merge:
    try:
        reply = chat.complete_json(_merge_messages(r, near), 'merge', MERGE_SCHEMA)
    except LLMError as exc:
        if str(exc).startswith('bad response: missing '):
            raise LLMError('bad response: invalid merge') from None
        raise
    keys = MERGE_SCHEMA['required']
    if not all(k in reply for k in keys) or reply['action'] not in ACTIONS or not isinstance(reply['why'], str):
        raise LLMError('bad response: invalid merge')
    scope = _scope_from(reply)
    if reply['action'] == 'narrow' and scope is not None and scope[0] == 'global':
        raise LLMError('bad response: invalid merge')
    why = reply['why'].strip()[:WHY_MAX] or None
    action = reply['action']
    by_id = {found.id: found for found in near}
    lesson_id = reply['lesson_id']
    target = by_id.get(lesson_id) if type(lesson_id) is int else None
    if action != 'new' and target is None:
        action = 'new'
    if (
        action == 'replace'
        and target is not None
        and not (target.kind in REPLACEABLE_KINDS and r.kind in REPLACEABLE_KINDS)
    ):
        action = 'new'
    if action in ('narrow', 'replace') and target is not None and _guarded(target):
        action = 'new'
    if action == 'new':
        target = None
    return _Merge(action, target, scope, why or '')


def _event(conn: psycopg.Connection, lesson_id: int, action: str, episode_id: int | None, detail: str | None) -> None:
    conn.execute(
        'insert into lesson_events (lesson_id, action, episode_id, detail) values (%s, %s, %s, %s)',
        (lesson_id, action, episode_id, detail),
    )


def _evidence(conn: psycopg.Connection, lesson_id: int, episode_id: int, stance: str) -> None:
    conn.execute(
        'insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, %s) on conflict do nothing',
        (lesson_id, episode_id, stance),
    )


def _insert(conn: psycopg.Connection, r: reflect.Reflection, detail: str | None, supersedes: int | None = None) -> int:
    row = conn.execute(
        'insert into lessons (kind, rule, scope_type, scope_value, status, supersedes_id)'
        " values (%s, %s, %s, %s, 'candidate', %s) returning id",
        (r.kind, r.lesson, r.scope_type, r.scope_value, supersedes),
    ).fetchone()
    assert row is not None
    lesson_id: int = row[0]
    assert r.episode_id is not None
    _evidence(conn, lesson_id, r.episode_id, 'support')
    _event(conn, lesson_id, 'new', r.episode_id, detail)
    return lesson_id


@dataclass(frozen=True)
class Sightings:
    episodes: int
    sessions: int
    days: int
    repos: int
    contradicts: int
    rejected: int = 0  # support rows the judge rejected; they count toward nothing above


def sightings_many(conn: psycopg.Connection, lesson_ids: list[int]) -> dict[int, Sightings]:
    """What each lesson's evidence adds up to; days are local days, repos the last part of each project path.

    Support rows the judge rejected are left out of every count but `rejected`.
    """
    rows = conn.execute(
        'select v.lesson_id, v.stance, e.session_id, e.started_at, e.project, v.verdict'
        ' from lesson_evidence v join episodes e on e.id = v.episode_id where v.lesson_id = any(%s)',
        (lesson_ids,),
    ).fetchall()
    found: dict[int, Sightings] = {}
    for lesson_id in lesson_ids:
        mine = [r for r in rows if r[0] == lesson_id]
        given = [r for r in mine if r[1] == 'support']
        support = [r for r in given if r[5] != 'rejected']
        repos = {reflect.repo_name(r[4]) for r in support} - {None}
        days = {r[3].astimezone().date() for r in support if r[3] is not None}
        found[lesson_id] = Sightings(
            len(support),
            len({r[2] for r in support}),
            len(days),
            len(repos),
            len(mine) - len(given),
            len(given) - len(support),
        )
    return found


def sightings(conn: psycopg.Connection, lesson_id: int) -> Sightings:
    return sightings_many(conn, [lesson_id])[lesson_id]


def count(n: int, noun: str) -> str:
    return f'{n} {noun}' if n == 1 else f'{n} {noun}s'


def qualifies(conn: psycopg.Connection, lesson_id: int) -> str | None:
    """None when the lesson's evidence meets the promotion bar, else the unmet parts."""
    row = conn.execute('select scope_type from lessons where id = %s', (lesson_id,)).fetchone()
    if row is None:
        return 'no lesson'
    s = sightings(conn, lesson_id)
    short = []
    if s.episodes < PROMOTE_AT:
        short.append(count(s.episodes, 'episode'))
    if s.sessions < MIN_SESSIONS:
        short.append(count(s.sessions, 'session'))
    if s.days < MIN_DAYS:
        short.append(count(s.days, 'day'))
    if row[0] == 'global' and s.repos < GLOBAL_MIN_REPOS and not _said_everywhere(conn, lesson_id):
        short.append(count(s.repos, 'repo'))
    return ', '.join(short) or None


def _said_everywhere(conn: psycopg.Connection, lesson_id: int) -> bool:
    """True when the judge found Ryan's own words saying this applies everywhere, in a row it kept."""
    row = conn.execute(
        "select 1 from lesson_evidence where lesson_id = %s and stance = 'support' and verdict = 'shown'"
        ' and everywhere limit 1',
        (lesson_id,),
    ).fetchone()
    return row is not None


def _supported(conn: psycopg.Connection, episode_id: int) -> bool:
    row = conn.execute(
        "select 1 from lesson_evidence where episode_id = %s and stance = 'support' limit 1", (episode_id,)
    ).fetchone()
    return row is not None


def _lock(conn: psycopg.Connection, lesson_id: int) -> Lesson | None:
    """The lesson as it is now, locked until the transaction ends."""
    row = conn.execute(f'select {_COLUMNS} from lessons l where l.id = %s for update', (lesson_id,)).fetchone()
    return Lesson(*row) if row else None


def _guarded(lesson: Lesson) -> bool:
    return lesson.human_edited or lesson.status in ('killed', 'replaced')


def apply(
    conn: psycopg.Connection,
    chat: Chat,
    embedder: embed.Embedder,
    embed_model: str,
    r: reflect.Reflection,
    *,
    promote: bool = True,
) -> Applied | None:
    """Turn a saved correction into a lesson, or strengthen one. None when there is nothing to do.

    With `promote` false a reinforce adds its evidence but never sets the lesson live (the judge decides that).
    """
    if not r.is_correction or r.lesson is None:
        return None
    if _supported(conn, r.episode_id):
        return None
    ensure_embedded(conn, embedder, embed_model)
    sha = embed.text_sha256(r.lesson)
    have = conn.execute('select 1 from embeddings where text_sha256 = %s and model = %s', (sha, embed_model)).fetchone()
    if have is None:
        _store_vectors(conn, embedder, embed_model, {sha: r.lesson})
    near = nearest(conn, sha, embed_model)
    if not near:
        merged = _Merge('new', None, None, '')
        detail = None
    else:
        merged = _ask_merge(chat, _proposal(r), near)
        detail = merged.why or None
    ep = r.episode_id
    with conn.transaction():
        # The merge call was slow: serialise applies of this episode, then re-check what it read before writing.
        conn.execute('select pg_advisory_xact_lock(%s, %s::int4)', (APPLY_LOCK_CLASS, ep))
        if _supported(conn, ep):
            return None
        old = _lock(conn, merged.target.id) if merged.target is not None else None
        action = merged.action if old is not None else 'new'
        if old is not None and action in ('narrow', 'replace') and _guarded(old):
            action = 'new'
        if action == 'new' or old is None:
            lesson_id = _insert(conn, r, detail)
            return Applied('new', lesson_id, 'candidate', tuple(near))
        if action == 'reinforce':
            _evidence(conn, old.id, ep, 'support')
            _event(conn, old.id, 'reinforce', ep, detail)
            status = old.status
            if promote and old.status == 'candidate' and not old.human_edited and qualifies(conn, old.id) is None:
                status = 'live'
                _event(conn, old.id, 'promote', ep, None)
            conn.execute('update lessons set status = %s, updated_at = now() where id = %s', (status, old.id))
            return Applied('reinforce', old.id, status, tuple(near), old)
        if action == 'narrow':
            scope, narrow_detail = _narrowed(conn, ep, old, merged.scope)
            if scope is not None:
                conn.execute(
                    'update lessons set scope_type = %s, scope_value = %s, updated_at = now() where id = %s',
                    (scope[0], scope[1], old.id),
                )
            else:
                conn.execute('update lessons set updated_at = now() where id = %s', (old.id,))
            _evidence(conn, old.id, ep, 'contradict')
            _event(conn, old.id, 'narrow', ep, narrow_detail)
            lesson_id = _insert(conn, r, detail)
            return Applied(action, lesson_id, 'candidate', tuple(near), old)
        conn.execute("update lessons set status = 'replaced', updated_at = now() where id = %s", (old.id,))
        _event(conn, old.id, 'replace', ep, detail)
        lesson_id = _insert(conn, r, detail, supersedes=old.id)
        return Applied(action, lesson_id, 'candidate', tuple(near), old)


def ready(conn: psycopg.Connection) -> list[int]:
    """Candidate lessons, not hand-edited, the judge may now promote, by id.

    Those at the bar, and global ones whose only unmet part is repos while a support row is unjudged: the judge
    may find Ryan saying "everywhere".
    """
    rows = conn.execute(
        "select id, scope_type from lessons where status = 'candidate' and not human_edited order by id"
    ).fetchall()
    out: list[int] = []
    for lesson_id, scope_type in rows:
        if qualifies(conn, lesson_id) is None:
            out.append(lesson_id)
            continue
        if scope_type != 'global':
            continue
        s = sightings(conn, lesson_id)
        if s.episodes < PROMOTE_AT or s.sessions < MIN_SESSIONS or s.days < MIN_DAYS:
            continue
        unjudged = conn.execute(
            "select 1 from lesson_evidence where lesson_id = %s and stance = 'support' and verdict is null limit 1",
            (lesson_id,),
        ).fetchone()
        if unjudged is not None:
            out.append(lesson_id)
    return out


def promote_judged(
    conn: psycopg.Connection,
    chat: judge.Chatty,
    lesson_id: int,
    *,
    model: str,
    observe: judge.Observer | None = None,
) -> str:
    """Judge the lesson's unjudged evidence, then set it live if it still qualifies.

    Returns `promoted`, `held: <unmet parts>` or `skipped` (it changed while the judge ran). Errors from the judge
    are not caught here.
    """
    if observe is None:
        judge.judge_lesson(conn, chat, lesson_id, model=model)
    else:
        judge.judge_lesson(conn, chat, lesson_id, model=model, observe=observe)
    with conn.transaction():
        now = _lock(conn, lesson_id)
        if now is None or now.status != 'candidate' or now.human_edited:
            return 'skipped'
        reason = qualifies(conn, lesson_id)
        if reason is not None:
            # Keep a failed event insert from aborting the judge's transaction.
            try:
                with conn.transaction():
                    conn.execute("set local lock_timeout = '100ms'")
                    _event(conn, lesson_id, 'hold', None, reason)
            except psycopg.Error:
                pass
            return f'held: {reason}'
        conn.execute("update lessons set status = 'live', updated_at = now() where id = %s", (lesson_id,))
        _event(conn, lesson_id, 'promote', None, 'judged')
    return 'promoted'


REMEMBER_WHY = 'Ryan asked an agent to remember this.'


def remember_merge(
    conn: psycopg.Connection,
    chat: Chat,
    embedder: embed.Embedder,
    embed_model: str,
    *,
    rule: str,
    kind: str,
    scope_type: str,
    scope_value: str | None,
    remembered_id: int,
) -> Applied | None:
    """File one remembered rule as a candidate lesson, or note it against the nearest one. None when already filed.

    There is no episode: no evidence is written and nothing is promoted. A narrow or a replace is a new candidate,
    and a reinforce adds an event only, so a remember never rewrites a lesson or revives a killed one. The lesson
    write and the row's `filed_at` happen in one transaction.
    """
    ensure_embedded(conn, embedder, embed_model)
    sha = embed.text_sha256(rule)
    have = conn.execute('select 1 from embeddings where text_sha256 = %s and model = %s', (sha, embed_model)).fetchone()
    if have is None:
        _store_vectors(conn, embedder, embed_model, {sha: rule})
    near = nearest(conn, sha, embed_model)
    merged = _Merge('new', None, None, '')
    if near:
        merged = _ask_merge(chat, _Proposal(kind, rule, scope_type, scope_value, REMEMBER_WHY), near)
    detail = f'remember #{remembered_id}'
    with conn.transaction():
        row = conn.execute('select filed_at from remembered where id = %s for update', (remembered_id,)).fetchone()
        if row is None or row[0] is not None:
            return None
        old = _lock(conn, merged.target.id) if merged.action == 'reinforce' and merged.target is not None else None
        if old is not None:
            _event(conn, old.id, 'reinforce', None, detail)
            conn.execute('update lessons set updated_at = now() where id = %s', (old.id,))
            lesson_id, applied = old.id, Applied('reinforce', old.id, old.status)
        else:
            new = conn.execute(
                'insert into lessons (kind, rule, scope_type, scope_value, status)'
                " values (%s, %s, %s, %s, 'candidate') returning id",
                (kind, rule, scope_type, scope_value),
            ).fetchone()
            assert new is not None
            lesson_id = new[0]
            _event(conn, lesson_id, 'new', None, detail)
            applied = Applied('new', lesson_id, 'candidate')
        conn.execute(
            'update remembered set filed_at = now(), lesson_id = %s, error = null where id = %s',
            (lesson_id, remembered_id),
        )
        return applied


class LessonNotFound(Exception):
    def __init__(self, lesson_id: int) -> None:
        super().__init__(f'no lesson {lesson_id}')
        self.lesson_id = lesson_id


def _scope_ok(scope: tuple[str, str | None]) -> tuple[str, str | None]:
    scope_type, value = scope
    if scope_type not in reflect.SCOPES:
        raise ValueError(f'bad scope type {scope_type!r}')
    if scope_type == 'global':
        if value is not None:
            raise ValueError('a global scope takes no value')
        return 'global', None
    if value is None or not value.strip():
        raise ValueError(f'scope {scope_type} needs a value')
    return scope_type, value.strip()


def edit(
    conn: psycopg.Connection,
    lesson_id: int,
    *,
    rule: str | None = None,
    kind: str | None = None,
    scope: tuple[str, str | None] | None = None,
    status: str | None = None,
) -> list[str]:
    """Change fields of a lesson by hand. Returns the names that changed; a hand edit is final for the reflector."""
    if rule is not None and not rule.strip():
        raise ValueError('rule is empty')
    if kind is not None and kind not in reflect.KINDS:
        raise ValueError(f'bad kind {kind!r}')
    if status is not None and status not in OFFERED_STATUSES:
        raise ValueError(f'bad status {status!r}')
    new_scope = _scope_ok(scope) if scope is not None else None
    with conn.transaction():
        row = conn.execute(
            'select rule, kind, scope_type, scope_value, status from lessons where id = %s for update', (lesson_id,)
        ).fetchone()
        if row is None:
            raise LessonNotFound(lesson_id)
        cur_rule, cur_kind, cur_type, cur_value, cur_status = row
        if status is not None and cur_status == 'replaced':
            raise ValueError(f'lesson {lesson_id} was replaced; edit its successor')
        changed: list[str] = []
        if rule is not None and rule.strip() != cur_rule:
            conn.execute('update lessons set rule = %s, embed_sha256 = null where id = %s', (rule.strip(), lesson_id))
            changed.append('rule')
        if kind is not None and kind != cur_kind:
            conn.execute('update lessons set kind = %s where id = %s', (kind, lesson_id))
            changed.append('kind')
        if new_scope is not None and new_scope != (cur_type, cur_value):
            conn.execute('update lessons set scope_type = %s, scope_value = %s where id = %s', (*new_scope, lesson_id))
            changed.append('scope')
        if status is not None and status != cur_status:
            conn.execute('update lessons set status = %s where id = %s', (status, lesson_id))
            changed.append('status')
        if not changed:
            return []
        conn.execute('update lessons set human_edited = true, updated_at = now() where id = %s', (lesson_id,))
        changed.sort()
        conn.execute(
            "insert into lesson_events (lesson_id, action, detail) values (%s, 'edit', %s)",
            (lesson_id, ', '.join(changed)),
        )
        return changed


def kill(conn: psycopg.Connection, lesson_id: int, reason: str | None = None) -> str:
    """Veto a lesson. Returns 'killed', 'already killed', or 'replaced' (a replaced lesson is never killed)."""
    with conn.transaction():
        row = conn.execute('select status from lessons where id = %s for update', (lesson_id,)).fetchone()
        if row is None:
            raise LessonNotFound(lesson_id)
        if row[0] == 'killed':
            return 'already killed'
        if row[0] == 'replaced':
            return 'replaced'
        conn.execute("update lessons set status = 'killed', updated_at = now() where id = %s", (lesson_id,))
        conn.execute(
            "insert into lesson_events (lesson_id, action, detail) values (%s, 'kill', %s)", (lesson_id, reason or None)
        )
        return 'killed'


@dataclass
class RescopeRow:
    lesson_id: int
    status: str
    scope_type: str
    old: str
    new: str | None
    outcome: str  # 'change', 'left' (no place) or 'skipped' (the row changed since it was read)


def rescope(conn: psycopg.Connection, apply: bool) -> list[RescopeRow]:
    """Repair stored scopes that name no place. Hand edits are skipped. Writes only when `apply` is true."""
    rows = conn.execute(
        'select l.id, l.status, l.scope_type, l.scope_value,'
        ' (select x.project from lesson_evidence e join episodes x on x.id = e.episode_id'
        '  where e.lesson_id = l.id order by e.created_at, e.episode_id limit 1)'
        " from lessons l where l.scope_type in ('repo', 'org', 'language') and not l.human_edited"
        ' order by l.id'
    ).fetchall()
    out: list[RescopeRow] = []
    for lesson_id, status, scope_type, old, project in rows:
        new = place_value(scope_type, old)
        if old == new:
            continue
        if new is None and scope_type == 'repo':
            new = place_value('repo', project)
        if new is None:
            out.append(RescopeRow(lesson_id, status, scope_type, old, None, 'left'))
            continue
        outcome = 'change'
        if apply:
            with conn.transaction():
                done = conn.execute(
                    'update lessons set scope_value = %s, updated_at = now()'
                    ' where id = %s and not human_edited and scope_value = %s',
                    (new, lesson_id, old),
                )
                if done.rowcount:
                    _event(conn, lesson_id, 'rescope', None, f'{scope_type}:{old} → {scope_type}:{new}'[:200])
                else:
                    outcome = 'skipped'
        out.append(RescopeRow(lesson_id, status, scope_type, old, new, outcome))
    return out


@dataclass
class RequalifyRow:
    lesson_id: int
    kind: str
    scope_type: str
    scope_value: str | None
    rule: str
    reason: str
    outcome: str  # 'demote', or 'skipped' (the row changed since it was read)


def requalify(
    conn: psycopg.Connection, apply: bool, *, chat: judge.Chatty | None = None, model: str | None = None
) -> list[RequalifyRow]:
    """List live lessons that fail the promotion bar; with `apply`, move them back to candidate. Hand edits stay.

    With a `chat`, each lesson's unjudged evidence is judged first (the verdicts are written even in a dry run), and
    the bar counts only evidence the judge kept. `model` names the judge in those verdicts and is then required.
    """
    if chat is not None and model is None:
        raise ValueError('requalify needs a model when it is given a chat')
    rows = conn.execute(
        "select id, kind, scope_type, scope_value, rule from lessons where status = 'live' and not human_edited"
        ' order by id'
    ).fetchall()
    out: list[RequalifyRow] = []
    for lesson_id, kind, scope_type, scope_value, rule in rows:
        if chat is not None and model is not None:
            judge.judge_lesson(conn, chat, lesson_id, model=model)
        reason = qualifies(conn, lesson_id)
        if reason is not None:
            out.append(RequalifyRow(lesson_id, kind, scope_type, scope_value, rule, reason, 'demote'))
    if not apply:
        return out
    for row in out:
        with conn.transaction():
            now = _lock(conn, row.lesson_id)
            reason = None if now is None or now.status != 'live' or now.human_edited else qualifies(conn, row.lesson_id)
            if reason is None:
                row.outcome = 'skipped'
                continue
            row.reason = reason
            conn.execute("update lessons set status = 'candidate', updated_at = now() where id = %s", (row.lesson_id,))
            _event(conn, row.lesson_id, 'demote', None, reason[:200])
    return out
