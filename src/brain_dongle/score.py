"""Score the reflector against the gold set: detection, lesson similarity and kind."""

import math
from dataclasses import dataclass, field
from typing import Protocol

import psycopg

from brain_dongle import reflect
from brain_dongle.llm import Chat, LLMError

MATCH = 0.75  # cosine threshold for "same lesson"; a guess that Ryan judges (spec, open questions)


class Embeds(Protocol):
    def embed(self, texts: list[str]) -> list[list[float]]: ...


@dataclass
class Pair:
    """One miss: a false negative, a false positive, a true positive whose lesson did not match, or an error.

    An 'error' pair is a label whose reply was bad: the LLMError message is in `reflector`.
    """

    kind: str  # 'fn' | 'fp' | 'mismatch' | 'error'
    episode_id: int
    gold: str | None
    reflector: str | None
    similarity: float | None = None


@dataclass
class Score:
    model: str
    prompt_version: str
    labeled: int
    tp: int = 0
    fp: int = 0
    fn: int = 0
    tn: int = 0
    pushback_tp: int = 0
    pushback_fp: int = 0
    pushback_fn: int = 0
    compared: int = 0
    matched: int = 0
    mean_similarity: float | None = None
    kind_right: int = 0
    errors: int = 0
    pairs: list[Pair] = field(default_factory=list)


def cosine(a: list[float], b: list[float]) -> float:
    dot = math.fsum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(math.fsum(x * x for x in a)) * math.sqrt(math.fsum(y * y for y in b))
    return dot / norm if norm > 0 else 0.0


def labeled_episodes(conn: psycopg.Connection) -> list[tuple[int, bool, str | None, str | None, bool]]:
    """Every label whose episode still exists."""
    return conn.execute(
        'select l.episode_id, l.is_correction, l.lesson, l.kind, l.pushback from gold_labels l'
        ' join episodes e on e.id = l.episode_id order by l.episode_id'
    ).fetchall()


def _reflection(conn: psycopg.Connection, chat: Chat, episode_id: int, again: bool) -> reflect.Reflection | str | None:
    """The reflection, or the error message when the model's reply was bad (now or at max attempts), or None."""
    if not again:
        found = reflect.get(conn, episode_id, chat.model)
        if found is not None:
            return found
        failed = reflect.attempts(conn, episode_id, chat.model)
        if failed is not None and failed[0] >= reflect.MAX_ATTEMPTS:
            return failed[1]
    ctx = reflect.load(conn, episode_id)
    if ctx is None:
        return None
    try:
        result = reflect.reflect(chat, ctx)
    except LLMError as exc:
        if not reflect.is_bad_reply(exc):
            raise
        reflect.record_failure(conn, episode_id, chat.model, str(exc))
        return str(exc)
    reflect.save(conn, result)
    return result


def score(conn: psycopg.Connection, chat: Chat, embedder: Embeds | None, model: str, *, again: bool = False) -> Score:
    """Score every label whose episode exists, store one `reflector_scores` row, return the counts and misses."""
    labels = labeled_episodes(conn)
    result = Score(model=model, prompt_version=reflect.PROMPT_VERSION, labeled=len(labels))
    similarities: list[float] = []
    for episode_id, is_correction, gold_lesson, gold_kind, gold_pushback in labels:
        got = _reflection(conn, chat, episode_id, again)
        if got is None:  # the episode vanished mid-run: skip it like the first query does
            continue
        if isinstance(got, str):
            result.errors += 1
            result.pairs.append(Pair('error', episode_id, gold_lesson if is_correction else None, got, None))
            continue
        says = got.is_correction
        says_pushback = says and got.signal == 'pushback'
        result.pushback_tp += gold_pushback and says_pushback
        result.pushback_fp += says_pushback and not gold_pushback
        result.pushback_fn += gold_pushback and not says_pushback
        lesson = got.lesson
        if is_correction and says:
            result.tp += 1
            result.kind_right += got.kind == gold_kind
            if embedder is not None:
                vectors = embedder.embed([gold_lesson or '', lesson or ''])
                similarity = cosine(vectors[0], vectors[1])
                similarities.append(similarity)
                if similarity >= MATCH:
                    result.matched += 1
                else:
                    result.pairs.append(Pair('mismatch', episode_id, gold_lesson, lesson, similarity))
        elif is_correction:
            result.fn += 1
            result.pairs.append(Pair('fn', episode_id, gold_lesson, None))
        elif says:
            result.fp += 1
            result.pairs.append(Pair('fp', episode_id, None, lesson))
        else:
            result.tn += 1
    result.labeled = result.tp + result.fp + result.fn + result.tn
    result.compared = len(similarities)
    result.mean_similarity = sum(similarities) / len(similarities) if similarities else None
    conn.execute(
        'insert into reflector_scores (model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared,'
        ' lessons_matched, mean_similarity, kind_right, errors, pushback_tp, pushback_fp, pushback_fn)'
        ' values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)',
        (
            result.model,
            result.prompt_version,
            result.labeled,
            result.tp,
            result.fp,
            result.fn,
            result.tn,
            result.compared,
            result.matched,
            result.mean_similarity,
            result.kind_right,
            result.errors,
            result.pushback_tp,
            result.pushback_fp,
            result.pushback_fn,
        ),
    )
    return result
