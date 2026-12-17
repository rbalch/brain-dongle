"""The evidence judge: does one episode show one lesson, and did the human say it applies everywhere?"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

import psycopg

from brain_dongle import reflect
from brain_dongle import score as gold_score
from brain_dongle.commands.show import clean
from brain_dongle.llm import LLMError

WHY_MAX = 200

JUDGE_SCHEMA: dict[str, Any] = {
    'type': 'object',
    'properties': {
        'shows': {'type': 'boolean'},
        'says_everywhere': {'type': 'boolean'},
        'why': {'type': 'string'},
    },
    'required': ['shows', 'says_everywhere', 'why'],
    'additionalProperties': False,
}

JUDGE_SYSTEM = (
    'You check one proposed lesson against one episode between a human (Ryan) and an AI coding agent. '
    + reflect._DATA_RULE
    + reflect._HUMAN
    + 'Set "shows" to true only when the human\'s own words or choices in this episode show the proposed rule. A '
    "paraphrase counts. A topic that is merely nearby does not count. An agent's report does not count. "
    'Set "says_everywhere" to true only when the human\'s own words say the rule applies everywhere or from now on '
    '(for example "always", "everywhere", "from now on", "in every repo"). Never set it because the rule sounds '
    'general. Answer with JSON: shows, says_everywhere, and why in one short sentence.'
)


class Chatty(Protocol):
    def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Verdict:
    shows: bool
    everywhere: bool
    why: str


@dataclass(frozen=True)
class JudgedLesson:
    id: int
    rule: str
    kind: str
    scope_type: str
    scope_value: str | None
    status: str
    human_edited: bool


Observer = Callable[[JudgedLesson, reflect.Context, Verdict, str], None]


@dataclass
class JudgeScore:
    pairs: int
    yes_right: int
    yes_total: int
    no_right: int
    no_total: int
    misses: list[tuple[int, str, bool, Verdict]]


def _messages(rule: str, ctx: reflect.Context) -> list[dict[str, str]]:
    calls = '\n'.join(ctx.calls) if ctx.calls else '(no tool calls)'
    body = '\n\n'.join(
        [
            reflect._block('proposed', rule),
            f'project: {ctx.project or "(unknown)"}',
            reflect._block('ask', ctx.ask),
            reflect._block('tool_calls', calls),
            reflect._block('final_reply', ctx.final or '(none)'),
            reflect._block('next_message', reflect._next(ctx)),
        ]
    )
    return [{'role': 'system', 'content': JUDGE_SYSTEM}, {'role': 'user', 'content': body}]


def ask(chat: Chatty, rule: str, ctx: reflect.Context) -> Verdict:
    """One model call: does this episode show this rule? Touches no database."""
    reply = chat.complete_json(_messages(rule, ctx), 'judge', JUDGE_SCHEMA)
    shows, everywhere, why = reply['shows'], reply['says_everywhere'], reply['why']
    if not (isinstance(shows, bool) and isinstance(everywhere, bool) and isinstance(why, str)):
        raise LLMError('bad response: invalid verdict')
    return Verdict(shows, everywhere, clean(why, limit=WHY_MAX))


def judge_lesson(
    conn: psycopg.Connection,
    chat: Chatty,
    lesson_id: int,
    *,
    model: str,
    again: bool = False,
    observe: Observer | None = None,
) -> list[tuple[int, Verdict]]:
    """Judge the lesson's support evidence (unjudged rows only unless `again`); commit each row."""
    row = conn.execute(
        'select id, rule, kind, scope_type, scope_value, status, human_edited from lessons where id = %s',
        (lesson_id,),
    ).fetchone()
    if row is None:
        raise LookupError(f'no lesson {lesson_id}')
    lesson = JudgedLesson(*row)
    judged_filter = '' if again else ' and verdict is null'
    episode_ids = [
        r[0]
        for r in conn.execute(
            "select episode_id from lesson_evidence where lesson_id = %s and stance = 'support'"
            + judged_filter
            + ' order by episode_id',
            (lesson_id,),
        ).fetchall()
    ]
    done: list[tuple[int, Verdict]] = []
    for episode_id in episode_ids:
        ctx = reflect.load(conn, episode_id)
        if ctx is None:
            continue
        verdict = ask(chat, lesson.rule, ctx)
        conn.execute(
            'update lesson_evidence set verdict = %s, everywhere = %s, why = %s, judged_at = now(), judge_model = %s'
            ' where lesson_id = %s and episode_id = %s',
            ('shown' if verdict.shows else 'rejected', verdict.everywhere, verdict.why, model, lesson_id, episode_id),
        )
        conn.commit()
        done.append((episode_id, verdict))
        if observe is not None:
            observe(lesson, ctx, verdict, model)
    return done


def score(conn: psycopg.Connection, chat: Chatty, *, seed: int = 1) -> JudgeScore:
    """Judge each gold lesson against its own episode (expected yes) and another label's episode (expected no)."""
    labels = [(r[0], r[2]) for r in gold_score.labeled_episodes(conn) if r[2]]
    n = len(labels)
    result = JudgeScore(0, 0, 0, 0, 0, [])
    if n == 0:
        return result
    step = 1 + (seed % (n - 1)) if n > 1 else 0
    for i, (episode_id, rule) in enumerate(labels):
        pairs = [(episode_id, True)]
        if n > 1:
            pairs.append((labels[(i + step) % n][0], False))
        for target, expected in pairs:
            ctx = reflect.load(conn, target)
            if ctx is None:
                continue
            verdict = ask(chat, rule, ctx)
            result.pairs += 1
            right = verdict.shows == expected
            if expected:
                result.yes_total += 1
                result.yes_right += right
            else:
                result.no_total += 1
                result.no_right += right
            if not right:
                result.misses.append((target, rule, expected, verdict))
    return result
