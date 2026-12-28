"""The dream: file the remember queue, then reflect every ready episode with several requests at a time.

Waiting `remembered` rows are filed first, one at a time (`remember.file`). Lessons merge one at a time.

Passes 1 and 2 (`reflect.reflect`) run in worker threads and never touch the database. The main thread saves each
reflection and applies its lesson (`lessons.apply`, pass 3), one episode at a time, so a rule an earlier episode
created is the nearest lesson for the next one. A session-level advisory lock allows one run at a time.
"""

import sys
import threading
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from typing import Any

import psycopg

from brain_dongle import decision_advice, decision_night, decision_screen, embed, lessons, llm, reflect, remember
from brain_dongle.config import Config
from brain_dongle.dream_progress import Progress

LOCK_KEY_SQL = "hashtextextended('bdongle dream' || current_schema(), 0)"  # one run at a time per schema
READY_AFTER = timedelta(hours=24)
YIELD_SECONDS = 30
BAD_STREAK = 5  # bad replies in a row, with no good one between, that fail the run
NOT_YIELDING = 'bdongle dream: metrics unreadable; not yielding'


class AlreadyRunning(Exception):
    """Another dream run holds the run lock."""


class DreamFailed(Exception):
    """The run stopped on an LLM or embed error, after its row was updated. The cause is the original error."""

    def __init__(self, error: Exception, result: 'Result') -> None:
        super().__init__(str(error))
        self.result = result


@dataclass
class Result:
    run_id: int
    reflected: int = 0
    pushback: int = 0
    corrections: int = 0
    new: int = 0
    reinforced: int = 0
    narrowed: int = 0
    replaced: int = 0
    left: int = 0
    episodes_failed: int = 0
    status: str = 'running'
    hit_until: bool = False
    error: str | None = None
    remembered_filed: int = 0
    remembered_failed: int = 0
    promoted: int = 0
    held: int = 0
    screen_skipped: int = 0


class Counting(llm.Chat):
    """A chat that counts this process's open requests, safely across threads."""

    def __init__(self, chat: llm.Chat) -> None:
        super().__init__(chat.url, chat.model, chat.timeout, chat.max_tokens)
        self.open = 0
        self._lock = threading.Lock()

    def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self.open += 1
        try:
            return super().complete_json(messages, name, schema)
        finally:
            with self._lock:
                self.open -= 1


_READY = (
    ' from episodes e where not exists (select 1 from reflections r where r.episode_id = e.id'
    ' and r.model = %s and r.prompt_version = %s)'
    ' and not exists (select 1 from decision_screen_skips s where s.episode_id = e.id'
    ' and s.dream_model = %s and s.dream_prompt_version = %s)'
    ' and not exists (select 1 from reflect_failures f where f.episode_id = e.id'
    ' and f.model = %s and f.prompt_version = %s and f.attempts >= %s)'
    ' and (exists (select 1 from episodes n where n.session_id = e.session_id and n.seq = e.seq + 1)'
    ' or e.ended_at < %s)'
)


def _ready_params(model: str, now: datetime) -> tuple[Any, ...]:
    version = reflect.PROMPT_VERSION
    return (model, version, model, version, model, version, reflect.MAX_ATTEMPTS, now - READY_AFTER)


def ready_ids(conn: psycopg.Connection, model: str, now: datetime) -> list[int]:
    """Episodes with no reflection yet whose next message exists or that ended over 24 h ago, oldest first."""
    rows = conn.execute('select e.id' + _READY + ' order by e.started_at, e.id', _ready_params(model, now)).fetchall()
    return [r[0] for r in rows]


def ready_count(conn: psycopg.Connection, model: str, now: datetime) -> int:
    row = conn.execute('select count(*)' + _READY, _ready_params(model, now)).fetchone()
    return row[0] if row else 0


def repeat_rate(conn: psycopg.Connection, model: str, since: datetime) -> tuple[int, int]:
    """(repeats, corrections) among this model's corrections since `since`.

    A correction is a reflection with a lesson and signal 'pushback'. A repeat is a correction whose lesson has support from an earlier episode in another session.
    """
    row = conn.execute(
        'with c as (select r.episode_id, e.session_id, e.started_at from reflections r'
        ' join episodes e on e.id = r.episode_id'
        " where r.model = %s and r.prompt_version = %s and r.is_correction and r.signal = 'pushback'"
        ' and e.started_at >= %s)'
        ' select count(*) filter (where exists ('
        "   select 1 from lesson_evidence a join lesson_evidence b on b.lesson_id = a.lesson_id and b.stance = 'support'"
        '   join episodes eb on eb.id = b.episode_id'
        "   where a.episode_id = c.episode_id and a.stance = 'support' and b.episode_id <> a.episode_id"
        '   and eb.started_at < c.started_at and eb.session_id <> c.session_id)), count(*) from c',
        (model, reflect.PROMPT_VERSION, since),
    ).fetchone()
    return (row[0], row[1]) if row else (0, 0)


class _Dream:
    def __init__(
        self,
        conn: psycopg.Connection,
        chat: Counting,
        embedder: embed.Embedder,
        embed_model: str,
        result: Result,
        cutoff: datetime | None,
        *,
        judge: bool = False,
        screen: decision_screen.Screen | None = None,
        advice: decision_advice.Advice | None = None,
    ) -> None:
        self.judge = judge
        self.screen = screen
        self.advice = advice
        self.conn = conn
        self.chat = chat
        self.embedder = embedder
        self.embed_model = embed_model
        self.result = result
        self.progress = Progress(conn, result, cutoff)
        self.failure: Exception | None = None
        self.owner: dict[Future[reflect.Reflection], int] = {}  # which episode each worker future reflects
        self.noted = False
        self.streak = 0

    def fail(self, exc: Exception) -> None:
        if self.failure is None:
            self.failure = exc

    def fail_attempt(self, exc: Exception) -> None:
        self.progress.extra_failures += 1
        self.fail(exc)

    def skip(self, episode_id: int, exc: llm.LLMError) -> None:
        """A bad reply is about one episode: record it and go on."""
        reflect.record_failure(self.conn, episode_id, self.chat.model, str(exc))
        self.result.episodes_failed += 1
        self.streak += 1
        if self.streak >= BAD_STREAK:
            self.fail(llm.LLMError(f'{BAD_STREAK} bad replies in a row (last: {exc})'))

    def apply(self, r: reflect.Reflection) -> None:
        try:
            if self.judge:  # the judge promotes, so a reinforce only adds evidence
                applied = lessons.apply(self.conn, self.chat, self.embedder, self.embed_model, r, promote=False)
            else:
                applied = lessons.apply(self.conn, self.chat, self.embedder, self.embed_model, r)
        except llm.LLMError as exc:
            if reflect.is_bad_reply(exc):
                self.skip(r.episode_id, exc)
            else:
                self.fail_attempt(exc)
            return
        except embed.EmbedError as exc:
            self.fail_attempt(exc)
            return
        self.streak = 0
        if applied is None:
            return
        if self.advice is not None:
            decision_advice.capture_merge(self.conn, self.advice, r, applied)
        res = self.result
        if applied.action == 'new':
            res.new += 1
        elif applied.action == 'reinforce':
            res.reinforced += 1
        elif applied.action == 'narrow':
            res.narrowed += 1
        elif applied.action == 'replace':
            res.replaced += 1

    def catch_up(self, model: str) -> None:
        """Apply stored corrections that have no support row: an earlier apply failed or was killed."""
        rows = self.conn.execute(
            'select r.episode_id from reflections r join episodes e on e.id = r.episode_id'
            ' where r.model = %s and r.prompt_version = %s and r.is_correction'
            " and not exists (select 1 from lesson_evidence l where l.episode_id = r.episode_id and l.stance = 'support')"
            f' and not {reflect.CATCH_UP_SKIPPED}'
            ' order by e.started_at, e.id',
            (model, reflect.PROMPT_VERSION, reflect.MAX_ATTEMPTS),
        ).fetchall()
        for (episode_id,) in rows:
            found = reflect.get(self.conn, episode_id, model)
            if found is not None:
                self.apply(found)
                self.progress.report()
            if self.failure is not None:
                return

    def file_remembered(
        self,
        busy: Callable[[], int | None],
        sleep: Callable[[float], None],
        until: datetime | None,
        clock: Callable[[], datetime],
    ) -> None:
        """File each waiting remembered row in turn, yielding to others. Sets `hit_until` when the window closes."""
        res = self.result
        for row_id in remember.waiting(self.conn):
            if until is not None and clock() >= until:
                res.hit_until = True
                return
            if not self.wait_for_others(busy, sleep, until, clock):
                res.hit_until = True
                return
            try:
                outcome = remember.file(self.conn, self.chat, self.embedder, self.embed_model, row_id)
            except (llm.LLMError, embed.EmbedError) as exc:
                self.fail_attempt(exc)
                return
            if outcome.startswith('error '):
                res.remembered_failed += 1
                self.streak += 1
                if self.streak >= BAD_STREAK:
                    self.fail(llm.LLMError(f'{BAD_STREAK} bad replies in a row (last: {outcome[6:]})'))
                    return
            elif outcome != 'skipped':
                res.remembered_filed += 1
                self.streak = 0
            self.progress.report()

    def promote_judged(
        self,
        busy: Callable[[], int | None],
        sleep: Callable[[float], None],
        until: datetime | None,
        clock: Callable[[], datetime],
    ) -> None:
        """Judge each lesson the judge may promote, one at a time, yielding to others. Sets `hit_until` at the window."""
        res = self.result
        streak = 0
        for lesson_id in lessons.ready(self.conn):
            if until is not None and clock() >= until:
                res.hit_until = True
                return
            if not self.wait_for_others(busy, sleep, until, clock):
                res.hit_until = True
                return
            try:
                if self.advice is None:
                    outcome = lessons.promote_judged(self.conn, self.chat, lesson_id, model=self.chat.model)
                else:
                    outcome = lessons.promote_judged(
                        self.conn,
                        self.chat,
                        lesson_id,
                        model=self.chat.model,
                        observe=partial(decision_advice.capture_judgment, self.conn, self.advice),
                    )
            except (llm.LLMError, embed.EmbedError) as exc:
                if isinstance(exc, llm.LLMError) and reflect.is_bad_reply(exc):
                    self.progress.extra_failures += 1
                    streak += 1
                    if streak >= BAD_STREAK:
                        self.fail(llm.LLMError(f'{BAD_STREAK} bad replies in a row (last: {exc})'))
                        return
                    continue
                self.fail_attempt(exc)
                return
            if outcome == 'promoted':
                res.promoted += 1
                streak = 0
            elif outcome.startswith('held'):
                res.held += 1
                streak = 0
            self.progress.report()

    def finish(self, future: 'Future[reflect.Reflection]') -> None:
        episode_id = self.owner.pop(future)
        try:
            r = future.result()
        except llm.LLMError as exc:
            if reflect.is_bad_reply(exc):
                self.skip(episode_id, exc)
            else:
                self.fail_attempt(exc)
            return
        if not r.is_correction:  # a correction is a good reply only once its merge pass is too
            self.streak = 0
        reflect.save(self.conn, r)
        res = self.result
        res.reflected += 1
        if r.signal in ('pushback', 'remember'):
            res.pushback += 1
        if r.is_correction and r.signal == 'pushback':
            res.corrections += 1
        self.progress.report(len(self.owner))
        if self.failure is None:
            self.apply(r)

    def drain(self, pending: set['Future[reflect.Reflection]'], *, below: int = 0) -> None:
        """Finish every completed future; with `below`, wait until fewer than that many are still open."""
        while True:
            done = {f for f in pending if f.done()}
            if not done and below and len(pending) >= below:
                done, _ = wait(pending, timeout=YIELD_SECONDS, return_when=FIRST_COMPLETED)
                if not done:
                    self.progress.report(len(self.owner))
                    continue
            if not done:
                return
            for future in done:
                pending.discard(future)
                self.finish(future)

    def wait_for_others(
        self,
        busy: Callable[[], int | None],
        sleep: Callable[[float], None],
        until: datetime | None,
        clock: Callable[[], datetime],
        *,
        strict: bool = False,
    ) -> bool:
        """Wait while anyone else uses the server. False when the window closes while waiting."""
        while True:
            seen = busy()
            if (seen is None and not strict) or (seen is not None and seen <= self.chat.open):
                if seen is None and not self.noted:
                    print(NOT_YIELDING, file=sys.stderr)
                    self.noted = True
                self.progress.report(len(self.owner))
                return True
            self.progress.report(len(self.owner), wait='metrics' if seen is None else 'spark')
            sleep(YIELD_SECONDS)
            if until is not None and clock() >= until:
                return False


def run(
    conn: psycopg.Connection,
    chat: llm.Chat,
    embedder: embed.Embedder,
    embed_model: str,
    model: str,
    *,
    now: datetime,
    until: datetime | None,
    limit: int | None,
    concurrency: int,
    busy: Callable[[], int | None],
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
    judge: bool = False,
    screen: decision_screen.Screen | None = None,
    advice: decision_advice.Advice | None = None,
    nightly: Config | None = None,
) -> Result:
    """Reflect the ready episodes. Raises AlreadyRunning, or DreamFailed once the run row is updated."""
    got = conn.execute(f'select pg_try_advisory_lock({LOCK_KEY_SQL})').fetchone()
    if not got or not got[0]:
        raise AlreadyRunning('another run is active')
    try:
        return _run(
            conn,
            chat,
            embedder,
            embed_model,
            model,
            now,
            until,
            limit,
            concurrency,
            busy,
            sleep,
            clock,
            judge=judge,
            screen=screen,
            advice=advice,
            nightly=nightly,
        )
    finally:
        try:
            conn.execute(f'select pg_advisory_unlock({LOCK_KEY_SQL})')
        except psycopg.Error:
            pass


def _run(
    conn: psycopg.Connection,
    chat: llm.Chat,
    embedder: embed.Embedder,
    embed_model: str,
    model: str,
    now: datetime,
    until: datetime | None,
    limit: int | None,
    concurrency: int,
    busy: Callable[[], int | None],
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
    *,
    judge: bool = False,
    screen: decision_screen.Screen | None = None,
    advice: decision_advice.Advice | None = None,
    nightly: Config | None = None,
) -> Result:
    conn.execute(
        "update dream_runs set status = 'failed', error = 'interrupted', finished_at = now() where status = 'running'"
    )
    row = conn.execute(
        "insert into dream_runs (status, model, prompt_version) values ('running', %s, %s) returning id",
        (model, reflect.PROMPT_VERSION),
    ).fetchone()
    assert row is not None
    result = Result(run_id=row[0])
    dream = _Dream(
        conn, Counting(chat), embedder, embed_model, result, until, judge=judge, screen=screen, advice=advice
    )
    limited = False
    try:
        dream.progress.report(stage='catch_up')
        dream.catch_up(model)
        if dream.failure is None:
            dream.progress.report(stage='notes')
            dream.file_remembered(busy, sleep, until, clock)
        if judge and dream.failure is None and not result.hit_until:
            dream.progress.report(stage='judging')
            dream.promote_judged(busy, sleep, until, clock)
        if dream.failure is None and not result.hit_until:
            dream.progress.report(stage='reflection')
            limited = _submit_all(dream, model, now, until, limit, concurrency, busy, sleep, clock)
        if nightly is not None and dream.failure is None:
            dream.progress.report(stage='decision')
            window = decision_night.Window(
                now, until, limit, clock, lambda: dream.wait_for_others(busy, sleep, until, clock, strict=True)
            )
            stopped = decision_night.run(conn, result.run_id, nightly, advice, window)
            result.hit_until = result.hit_until or stopped
        elif advice is not None and dream.failure is None and not result.hit_until:
            dream.progress.report(stage='decision')
            decision_advice.process(
                conn,
                advice,
                can_start=lambda: (
                    (until is None or clock() < until) and dream.wait_for_others(busy, sleep, until, clock)
                ),
                until=until,
                clock=clock,
                complete=dream.progress.advice_complete,
            )
        result.left = ready_count(conn, model, now)
    except BaseException as exc:
        _store(conn, result, 'failed', type(exc).__name__)
        dream.progress.report(reason='interrupted' if isinstance(exc, (KeyboardInterrupt, SystemExit)) else 'error')
        raise
    if dream.failure is not None:
        _store(conn, result, 'failed', str(dream.failure))
        dream.progress.report(reason='embedding' if isinstance(dream.failure, embed.EmbedError) else 'model')
        raise DreamFailed(dream.failure, result) from dream.failure
    _store(conn, result, 'stopped' if result.hit_until or limited else 'ok', None)
    dream.progress.report(reason='time' if result.hit_until else 'limit' if limited else None)
    return result


def _submit_all(
    dream: _Dream,
    model: str,
    now: datetime,
    until: datetime | None,
    limit: int | None,
    concurrency: int,
    busy: Callable[[], int | None],
    sleep: Callable[[float], None],
    clock: Callable[[], datetime],
) -> bool:
    """Submit ready episodes until the queue, the limit, the window or a failure ends it. True when the limit did."""
    conn, result = dream.conn, dream.result
    queue = ready_ids(conn, model, now)
    progress = dream.progress
    progress.planned = progress.queued = len(queue) if limit is None else min(limit, len(queue))
    progress.report(force=True)
    pending: set[Future[reflect.Reflection]] = set()
    submitted = 0
    limited = False
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        try:
            for index, episode_id in enumerate(queue, 1):
                if limit is not None and submitted >= limit:
                    limited = True
                    break
                dream.drain(pending, below=concurrency)
                if dream.failure is not None:
                    break
                if not dream.wait_for_others(busy, sleep, until, clock):
                    result.hit_until = True
                    break
                if until is not None and clock() >= until:
                    result.hit_until = True
                    break
                if dream.screen is not None and decision_screen.night_skip(conn, dream.screen, episode_id, model):
                    result.screen_skipped += 1
                    result.reflected += 1
                    submitted += 1
                    progress.queued -= 1
                    progress.report(len(pending))
                    continue
                ctx = reflect.load(conn, episode_id)
                if ctx is None:
                    # A later item can still fill this slot when the limit capped the batch.
                    progress.queued = min(progress.queued, len(queue) - index)
                    continue
                future = pool.submit(reflect.reflect, dream.chat, ctx)
                dream.owner[future] = episode_id
                pending.add(future)
                submitted += 1
                progress.queued -= 1
                progress.report(len(pending), force=submitted == 1)
        finally:
            while pending:
                dream.drain(pending, below=1)
    return limited and dream.failure is None


def _store(conn: psycopg.Connection, result: Result, status: str, error: str | None) -> None:
    result.status = status
    result.error = error
    conn.execute(
        'update dream_runs set finished_at = now(), status = %s, error = %s, reflected = %s, corrections = %s,'
        ' lessons_new = %s, lessons_reinforced = %s, lessons_narrowed = %s, lessons_replaced = %s, episodes_failed = %s where id = %s',
        (
            status,
            error,
            result.reflected,
            result.corrections,
            result.new,
            result.reinforced,
            result.narrowed,
            result.replaced,
            result.episodes_failed,
            result.run_id,
        ),
    )
