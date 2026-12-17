"""Advisory outcomes for delivered lessons and later settled episodes."""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg.rows import class_row, dict_row
from psycopg.types.json import Jsonb

from brain_dongle import dream, prime, systemone

if TYPE_CHECKING:
    from brain_dongle.decision_night import Stage

CASE_PREFIX = 'outcome:'
LOCK = "hashtextextended('lesson outcomes:' || current_schema(), 0)"

APPLICABILITY = {
    'applicable': 'The request creates a concrete opportunity to use the lesson.',
    'no_opportunity': 'The request has no situation where this lesson would apply.',
    'unknown': 'The request gives insufficient evidence to tell whether the lesson applies.',
}
OUTCOMES = {
    'followed': 'The response shows that the agent used the lesson.',
    'missed': 'The response shows that the agent failed to use the applicable lesson.',
    'corrected': 'Ryan explicitly corrected the agent for failing to apply the lesson.',
    'overridden': 'Ryan explicitly chose an exception to the lesson.',
    'unknown': 'The exchange does not establish any of these outcomes.',
}


@dataclass(frozen=True)
class Delivery:
    id: int
    at: datetime
    tool: str
    via: str
    host: str | None
    source_session_id: str | None
    cwd: str
    lesson_id: int
    lesson_snapshot: dict[str, Any] | None


@dataclass(frozen=True)
class Episode:
    id: int
    ask_source: str
    ask_text: str
    final_text: str | None
    settled: bool
    reliable: bool
    next_id: int | None
    next_source: str | None
    next_ask: str | None


_EPISODES = """
    with matches as (
        select id, cwd from sessions
        where host = %(host)s and source = %(tool)s and source_session_id = %(session)s
        limit 2
    ), ordered as (
        select e.*, count(*) over (partition by e.seq) as same_seq
        from episodes e join matches m on m.id = e.session_id
        where (select count(*) from matches) = 1 and (%(global_behavior)s or m.cwd = %(cwd)s)
    )
    select e.id, ask.source_turn_id as ask_source, e.ask_text, e.final_text,
           (exists (select 1 from ordered following where following.seq = e.seq + 1
                         and (%(now)s::timestamptz is null or following.started_at <= %(now)s::timestamptz))
              or coalesce(e.ended_at < coalesce(%(now)s::timestamptz, now()) - %(settlement)s, false)) as settled,
           (e.same_seq = 1 and not exists (
               select 1 from turns t join file_versions fv on fv.id = t.file_version_id
               where t.session_id = e.session_id and t.seq between e.first_seq and e.last_seq
                 and (fv.host <> %(host)s or fv.source <> %(tool)s)
           )) as reliable,
           n.id as next_id, next_ask.source_turn_id as next_source, n.ask_text as next_ask
    from ordered e
    join turns ask on ask.id = e.ask_turn_id
    left join ordered n on n.seq = e.seq + 1 and n.same_seq = 1
        and n.started_at > e.started_at and n.project is not distinct from e.project
        and (%(now)s::timestamptz is null or n.started_at <= %(now)s::timestamptz)
        and exists (
            select 1 from turns t join file_versions fv on fv.id = t.file_version_id
            where t.id = n.ask_turn_id and fv.host = %(host)s and fv.source = %(tool)s
        )
    left join turns next_ask on next_ask.id = n.ask_turn_id
    where e.started_at > %(delivered_at)s
      and (%(now)s::timestamptz is null or e.ended_at <= %(now)s::timestamptz)
    order by e.seq, e.id
"""


def _episodes(
    conn: psycopg.Connection, delivery: Delivery, snapshot: dict[str, Any], now: datetime | None
) -> list[Episode]:
    if (
        delivery.via != 'prime'
        or delivery.tool not in ('claude', 'codex', 'pi')
        or not delivery.host
        or not delivery.source_session_id
    ):
        return []
    global_behavior = snapshot['scope_type'] == 'global' and snapshot['kind'] in prime.GLOBAL_KINDS
    with conn.cursor(row_factory=class_row(Episode)) as cur:
        return cur.execute(
            _EPISODES,
            {
                'session': delivery.source_session_id,
                'settlement': dream.READY_AFTER,
                'host': delivery.host,
                'tool': delivery.tool,
                'delivered_at': delivery.at,
                'global_behavior': global_behavior,
                'cwd': delivery.cwd,
                'now': now,
            },
        ).fetchall()


def _choice(
    client: systemone.SystemOneClient,
    state: dict[str, Any],
    name: str,
    options: dict[str, str],
    sources: dict[str, str],
    *,
    retry_errors: bool,
) -> tuple[str, set[int]]:
    try:
        answers = client.ask(
            state,
            {
                name: {'type': 'choice', 'criteria': options},
                'evidence': {'type': 'choice', 'criteria': {**sources, 'none': 'No episode supports the verdict.'}},
            },
        )
        choice, evidence = answers[name]['choice'], answers['evidence']['choice']
        if choice in options and evidence in sources:
            return choice, {int(evidence)}
    except (systemone.SystemOneError, ValueError, KeyError, TypeError):
        if retry_errors:
            raise
        # The manual report keeps its historical behavior of recording service failures as unknown.
    return 'unknown', set()


def _evaluate(
    client: systemone.SystemOneClient, snapshot: dict[str, Any], episode: Episode, *, retry_errors: bool = False
) -> tuple[str, str | None, list[int]]:
    state: dict[str, Any] = {'lesson': snapshot, 'episode': {'id': episode.id, 'ask': episode.ask_text}}
    sources = {str(episode.id): 'The request in this episode establishes whether there is an opportunity.'}
    applicability, evidence = _choice(client, state, 'applicability', APPLICABILITY, sources, retry_errors=retry_errors)
    if applicability != 'applicable':
        return applicability, None, sorted(evidence)
    state = {**state, 'episode': {**state['episode'], 'reply': episode.final_text}}
    sources[str(episode.id)] = 'The request or reply in this episode shows what happened.'
    if episode.next_id is not None:
        state['next_episode'] = {'id': episode.next_id, 'ask': episode.next_ask}
        sources[str(episode.next_id)] = 'The next request explicitly corrects the reply or states an exception.'
    outcome, supporting = _choice(client, state, 'outcome', OUTCOMES, sources, retry_errors=retry_errors)
    return applicability, outcome, sorted(evidence | supporting)


def _record_episode(
    conn: psycopg.Connection,
    client: systemone.SystemOneClient,
    delivery: Delivery,
    snapshot: dict[str, Any],
    episode: Episode,
    stage: Stage | None,
) -> bool:
    previous = conn.execute(
        """
        select o.serve_id, o.awaiting_evidence from lesson_outcomes o
        join serve_lessons sl using (serve_id, lesson_id)
        join serves s on s.id = sl.serve_id
        where o.episode_id = %s and o.lesson_id = %s and sl.lesson_snapshot = %s
          and (s.host, s.tool, s.source_session_id) = (%s, %s, %s)
        """,
        (episode.id, delivery.lesson_id, Jsonb(snapshot), delivery.host, delivery.tool, delivery.source_session_id),
    ).fetchone()
    ready = episode.settled and episode.reliable and bool(episode.final_text and episode.final_text.strip())
    if previous is not None and (not previous[1] or not ready):
        return True
    if stage is not None and not stage.start():
        return False
    if stage is not None and ready:
        return _night_episode(conn, client, delivery, snapshot, episode, stage, previous)
    with conn.transaction():
        applicability, outcome, evidence = _evaluate(client, snapshot, episode) if ready else ('unknown', None, [])
        _save(conn, delivery, episode, previous, applicability, outcome, evidence, awaiting=not ready)
        if stage is not None:
            stage.complete(1)
    return True


def _night_episode(
    conn: psycopg.Connection,
    client: systemone.SystemOneClient,
    delivery: Delivery,
    snapshot: dict[str, Any],
    episode: Episode,
    stage: Stage,
    previous: tuple[int, bool] | None,
) -> bool:
    identity = (
        'opportunity-1',
        client.model,
        delivery.host,
        delivery.tool,
        delivery.source_session_id,
        delivery.lesson_id,
        snapshot,
        episode.ask_source,
        episode.ask_text,
        episode.final_text,
        episode.next_source,
        episode.next_ask,
    )
    fingerprint = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    cached = conn.execute(
        'select applicability, outcome, supports_ask, supports_next from decision_night_opportunities'
        ' where fingerprint = %s',
        (fingerprint,),
    ).fetchone()
    if cached is not None:
        applicability, outcome, supports_ask, supports_next = cached
        evidence = [
            episode_id
            for supported, episode_id in ((supports_ask, episode.id), (supports_next, episode.next_id))
            if supported and episode_id is not None
        ]
        with conn.transaction():
            _save(conn, delivery, episode, previous, applicability, outcome, evidence, awaiting=False)
        return True
    try:
        applicability, outcome, evidence = _evaluate(client, snapshot, episode, retry_errors=True)
    except (systemone.SystemOneError, ValueError, KeyError, TypeError):
        stage.complete(errors=1)
        return True
    with conn.transaction():
        conn.execute(
            'insert into decision_night_opportunities (fingerprint, applicability, outcome, supports_ask, supports_next)'
            ' values (%s, %s, %s, %s, %s)',
            (fingerprint, applicability, outcome, episode.id in evidence, episode.next_id in evidence),
        )
        _save(conn, delivery, episode, previous, applicability, outcome, evidence, awaiting=False)
        stage.complete(1)
    return True


def _save(
    conn: psycopg.Connection,
    delivery: Delivery,
    episode: Episode,
    previous: tuple[int, bool] | None,
    applicability: str,
    outcome: str | None,
    evidence: list[int],
    *,
    awaiting: bool,
) -> None:
    conn.execute(
        """
        insert into lesson_outcomes
            (serve_id, lesson_id, episode_id, applicability, outcome, supporting_episode_ids, awaiting_evidence)
        values (%s, %s, %s, %s, %s, %s, %s)
        on conflict (serve_id, lesson_id, episode_id) do update
        set applicability = excluded.applicability, outcome = excluded.outcome,
            supporting_episode_ids = excluded.supporting_episode_ids,
            awaiting_evidence = excluded.awaiting_evidence, evaluated_at = now()
        """,
        (
            previous[0] if previous else delivery.id,
            delivery.lesson_id,
            episode.id,
            applicability,
            outcome,
            evidence,
            awaiting,
        ),
    )


def refresh(
    conn: psycopg.Connection, client: systemone.SystemOneClient, days: int, *, stage: Stage | None = None
) -> None:
    """Evaluate settled episodes. Nightly work commits each input before taking the next."""
    if stage is None:
        with conn.transaction():
            conn.execute(f'select pg_advisory_xact_lock({LOCK})')
            _refresh(conn, client, days, None)
        return

    lock = conn.execute(f'select pg_try_advisory_lock({LOCK})').fetchone()
    if not lock or not lock[0]:
        stage.reason = 'outcome refresh active'
        return
    try:
        _refresh(conn, client, days, stage)
    finally:
        conn.execute(f'select pg_advisory_unlock({LOCK})')


def _refresh(conn: psycopg.Connection, client: systemone.SystemOneClient, days: int, stage: Stage | None) -> None:
    now = stage.window.now if stage is not None else None
    with conn.cursor(row_factory=class_row(Delivery)) as cur:
        deliveries = cur.execute(
            """
            select s.id, s.at, s.tool, s.via, s.host, s.source_session_id, s.cwd, sl.lesson_id, sl.lesson_snapshot
            from serves s join serve_lessons sl on sl.serve_id = s.id
            where s.at >= coalesce(%s::timestamptz, now()) - %s * interval '1 day'
              and (%s::timestamptz is null or s.at <= %s)
            order by s.at, s.id, sl.position
            """,
            (now, days, now, now),
        ).fetchall()
    for delivery in deliveries:
        if stage is not None:
            stage.window.check()
        snapshot = delivery.lesson_snapshot
        identity = (delivery.id, delivery.lesson_id)
        episodes = _episodes(conn, delivery, snapshot, now) if snapshot is not None else []
        if not episodes or snapshot is None:
            if not _record_unknown(conn, identity, stage):
                return
            continue
        for episode in episodes:
            if not _record_episode(conn, client, delivery, snapshot, episode, stage):
                return
        conn.execute(
            'delete from lesson_outcomes where serve_id = %s and lesson_id = %s and episode_id is null', identity
        )


def _record_unknown(conn: psycopg.Connection, identity: tuple[int, int], stage: Stage | None) -> bool:
    if stage is not None:
        if conn.execute(
            'select 1 from lesson_outcomes where serve_id = %s and lesson_id = %s and episode_id is null', identity
        ).fetchone():
            return True
        if not stage.start():
            return False
    with conn.transaction():
        conn.execute(
            'insert into lesson_outcomes (serve_id, lesson_id, applicability)'
            " values (%s, %s, 'unknown') on conflict do nothing",
            identity,
        )
        if stage is not None:
            stage.complete(1)
    return True


def report(conn: psycopg.Connection, days: int) -> dict[str, Any]:
    rows = conn.execute(
        """
        select o.id, o.applicability, o.outcome from lesson_outcomes o
        join serves s on s.id = o.serve_id
        where s.at >= now() - %s * interval '1 day' order by o.id
        """,
        (days,),
    ).fetchall()
    applicability = Counter(row[1] for row in rows)
    outcomes = Counter(row[2] for row in rows if row[1] == 'applicable')
    return {
        'days': days,
        'opportunities': applicability['applicable'],
        'no_opportunity': applicability['no_opportunity'],
        'unknown': applicability['unknown'],
        'outcomes': {name: outcomes[name] for name in OUTCOMES},
        'case_ids': [f'{CASE_PREFIX}{row[0]}' for row in rows],
    }


def show(conn: psycopg.Connection, case_id: int) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """
            select o.*, sl.lesson_snapshot, s.at as served_at, s.host, s.tool, s.source_session_id
            from lesson_outcomes o join serve_lessons sl using (serve_id, lesson_id)
            join serves s on s.id = o.serve_id where o.id = %s
            """,
            (case_id,),
        ).fetchone()
