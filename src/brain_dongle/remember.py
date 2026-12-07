"""Filing the remember queue: each waiting `remembered` row becomes a candidate lesson, or reinforces one.

The model restates the text as one rule and picks its kind and scope (a scope Ryan stated wins). The M3 merge pass then
adds a candidate or reinforces the nearest lesson (`lessons.remember_merge`), which files the row in the same
transaction. A row whose reply was bad is retried once more by a later run, then given up.
"""

from typing import Any

import psycopg

from brain_dongle import embed, lessons, reflect
from brain_dongle.llm import Chat, LLMError

ERROR_MAX = 200
GAVE_UP = 'gave up:'

REMEMBER_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'properties': {
        'lesson': {'type': 'string'},
        'kind': {'type': 'string', 'enum': list(reflect.KINDS)},
        'scope_type': {'type': 'string', 'enum': list(reflect.SCOPES)},
        'scope_value': {'type': ['string', 'null']},
    },
    'required': ['lesson', 'kind', 'scope_type', 'scope_value'],
    'additionalProperties': False,
}
REMEMBER_SYSTEM = (
    'You file one note for an AI coding agent that works for one human. The note is something the human asked an '
    'agent to remember. '
    + reflect._DATA_RULE
    + 'Restate the note as one rule of at most 20 words: one imperative rule or one plain fact an agent could use '
    'next time. One idea only: no examples, no reasons, no second rule. Pick its kind: "fact" (something true about a '
    'project, system or the human), "decision" (a choice made, with its reason), "preference" (how the human likes '
    'things done), "behavior" (how the agent should act or work), "workflow" (a sequence of steps or a process). '
    'Pick its scope: "repo" when it is about the repo named below (scope_value is the repo), "language" (scope_value '
    'is the language), "org" (scope_value is the organisation), or "global" (scope_value is null) only when it '
    "applies to how the human works everywhere. A fact about one client's or project's systems is never global. "
    'Answer with JSON.'
)


def waiting(conn: psycopg.Connection) -> list[int]:
    """Rows not filed and not given up on, oldest first."""
    rows = conn.execute(
        "select id from remembered where filed_at is null and coalesce(error, '') not like %s order by id",
        (f'{GAVE_UP}%',),
    ).fetchall()
    return [r[0] for r in rows]


def _messages(text: str, repo: str | None) -> list[dict[str, str]]:
    body = '\n\n'.join([reflect._block('remember', text), reflect._block('repo', repo or 'none')])
    return [{'role': 'system', 'content': REMEMBER_SYSTEM}, {'role': 'user', 'content': body}]


def _proposal(
    chat: Chat, text: str, repo: str | None, stated: tuple[str, str | None] | None
) -> tuple[str, str, str, str | None]:
    """(rule, kind, scope_type, scope_value) from the model's reply, checked as a reflected lesson is."""
    raw = chat.complete_json(_messages(text, repo), 'remember', REMEMBER_SCHEMA)
    checked = {**raw, 'is_correction': True}
    if stated is not None:
        checked.update(scope_type='global', scope_value=None)  # replaced below, so the model's scope is not judged
    _, rule, kind, scope_type, scope_value = reflect._normalise(checked, repo)
    assert rule is not None
    assert kind is not None
    assert scope_type is not None
    if stated is not None:
        scope_type, scope_value = stated
    return rule, kind, scope_type, scope_value


def _clean(exc: Exception) -> str:
    return ' '.join(str(exc).split())[:ERROR_MAX]


def _give(conn: psycopg.Connection, row_id: int, before: str | None, exc: Exception) -> str:
    """Record a bad reply: the first sets `error`, the second gives up."""
    message = _clean(exc)
    stored = message if before is None else before if before.startswith(GAVE_UP) else f'{GAVE_UP} {message}'
    conn.execute('update remembered set error = %s where id = %s and filed_at is null', (stored, row_id))
    return f'error {message}'


def file(conn: psycopg.Connection, chat: Chat, embedder: embed.Embedder, embed_model: str, row_id: int) -> str:
    """File one row. Returns `new #<id>`, `reinforce #<id>`, `skipped` (already filed) or `error <cause>` (bad reply).

    Any other failure (a transport error, an embed error) propagates and leaves the row as it was.
    """
    row = conn.execute(
        'select text, scope_type, scope_value, repo, filed_at, error from remembered where id = %s', (row_id,)
    ).fetchone()
    if row is None or row[4] is not None or (row[5] or '').startswith(GAVE_UP):
        return 'skipped'
    text, scope_type, scope_value, repo, _, before = row
    stated = (scope_type, scope_value) if scope_type is not None else None
    try:
        rule, kind, new_type, new_value = _proposal(chat, text, repo, stated)
        applied = lessons.remember_merge(
            conn,
            chat,
            embedder,
            embed_model,
            rule=rule,
            kind=kind,
            scope_type=new_type,
            scope_value=new_value,
            remembered_id=row_id,
        )
    except LLMError as exc:
        if not reflect.is_bad_reply(exc):
            raise
        return _give(conn, row_id, before, exc)
    if applied is None:
        return 'skipped'
    return f'{applied.action} #{applied.lesson_id}'
