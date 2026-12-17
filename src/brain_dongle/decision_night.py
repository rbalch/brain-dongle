"""Bounded decision work under the dream lock and its pending aggregate recap."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from psycopg import Connection
from psycopg.rows import dict_row

from brain_dongle import (
    approval_hosts,
    decision_advice,
    decision_extract,
    decision_outcomes,
    decision_review,
    llm,
    systemone,
)
from brain_dongle.config import Config

STAGES = ('extraction', 'advice', 'opportunities', 'audit')
OUTCOME_DAYS = 30


class Deadline(Exception):
    """The dream window has closed."""


@dataclass
class Window:
    now: datetime
    until: datetime | None
    limit: int | None
    clock: Callable[[], datetime]
    wait: Callable[[], bool]

    def check(self) -> None:
        if self.until is not None and self.clock() >= self.until:
            raise Deadline

    def timeout(self, maximum: float) -> float:
        self.check()
        if not self.wait():
            raise Deadline
        if self.until is None:
            return maximum
        remaining = (self.until - self.clock()).total_seconds()
        if remaining <= 0:
            raise Deadline
        return min(maximum, remaining)


@dataclass
class Stage:
    conn: Connection
    run_id: int
    name: str
    window: Window
    processed: int = 0
    reason: str | None = None

    def start(self) -> bool:
        self.window.check()
        if self.window.limit is not None and self.processed >= self.window.limit:
            self.reason = 'limit'
            return False
        return True

    def complete(self, changed: int = 0, errors: int = 0) -> None:
        self.conn.execute(
            'update decision_nights set processed = processed + 1, changed = changed + %s, errors = errors + %s'
            ' where run_id = %s and stage = %s',
            (changed, errors, self.run_id, self.name),
        )
        self.processed += 1


class NightChat(llm.Chat):
    def __init__(self, url: str, model: str, window: Window) -> None:
        super().__init__(url, model)
        self.window = window

    def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]:
        client = llm.Chat(self.url, self.model, timeout=self.window.timeout(self.timeout), max_tokens=self.max_tokens)
        return client.complete_json(messages, name, schema)


class NightClient(systemone.SystemOneClient):
    def __init__(self, client: systemone.SystemOneClient, window: Window) -> None:
        super().__init__(client.base_url, client.model, timeout=client.timeout)
        self.window = window

    def ask(self, state: Any, questions: dict[str, dict[str, Any]]) -> dict[str, dict[str, Any]]:
        client = systemone.SystemOneClient(self.base_url, self.model, timeout=self.window.timeout(self.timeout))
        return client.ask(state, questions)


def _advice(conn: Connection, advice: decision_advice.Advice | None, stage: Stage) -> None:
    if advice is not None and not approval_hosts.trusted_origin(advice.client.base_url):
        stage.reason = 'unverified Decision transport'
        return
    if advice is None:
        stage.reason = 'no active advice policy'
        return
    client = NightClient(advice.client, stage.window)
    decision_advice.process(
        conn,
        decision_advice.Advice(advice.policy_id, client),
        can_start=stage.start,
        until=None,
        clock=stage.window.clock,
        complete=stage.complete,
    )


def _opportunities(conn: Connection, cfg: Config, stage: Stage) -> None:
    assert cfg.decision_url is not None and cfg.decision_model is not None
    if not approval_hosts.trusted_origin(cfg.decision_url):
        stage.reason = 'unverified Decision transport'
        return
    client = NightClient(systemone.SystemOneClient(cfg.decision_url, cfg.decision_model), stage.window)
    decision_outcomes.refresh(conn, client, OUTCOME_DAYS, stage=stage)


def _audit(conn: Connection, stage: Stage) -> None:
    if stage.start():
        stage.window.timeout(1)
        with conn.transaction():
            changed = decision_review.update_policy_queue(conn, limit=stage.window.limit)
            stage.complete(changed)


def run(conn: Connection, run_id: int, cfg: Config, advice: decision_advice.Advice | None, window: Window) -> bool:
    """Run each stage once. Already committed inputs survive a stop or interruption."""
    steps: tuple[Callable[[Stage], object], ...] = (
        lambda stage: decision_extract.extract(conn, cfg, window.now, stage=stage),
        lambda stage: _advice(conn, advice, stage),
        lambda stage: _opportunities(conn, cfg, stage),
        lambda stage: _audit(conn, stage),
    )
    with conn.cursor() as cur:
        cur.executemany(
            'insert into decision_nights (run_id, stage) values (%s, %s)', [(run_id, name) for name in STAGES]
        )
    stopped = False
    for name, step in zip(STAGES, steps, strict=True):
        stage = Stage(conn, run_id, name, window)
        errors = 0
        try:
            window.check()
            step(stage)
            if stage.processed == 0 and stage.reason is None:
                stage.reason = 'no new input'
        except Deadline:
            stage.reason = 'deadline'
            stopped = True
        except decision_extract.ExtractError:
            errors = 1
            stage.reason = 'extraction unavailable'
        except BaseException:
            stage.reason = 'interrupted'
            raise
        finally:
            conn.execute(
                'update decision_nights set finished_at = now(), skip_reason = %s, errors = errors + %s'
                ' where run_id = %s and stage = %s',
                (stage.reason, errors, run_id, name),
            )
    return stopped


def status(conn: Connection, *, enabled: bool) -> dict[str, dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(
            """
            select distinct on (stage) stage, processed, changed, errors,
                case when n.finished_at is null and r.status = 'failed' then 'interrupted' else skip_reason end as skip_reason,
                max(n.finished_at) filter (
                    where errors = 0 and (skip_reason is null or skip_reason in ('no new input', 'limit'))
                ) over (partition by stage) as succeeded_at
            from decision_nights n join dream_runs r on r.id = n.run_id
            order by stage, run_id desc
            """
        ).fetchall()
    by_stage = {row['stage']: row for row in rows}
    result = {}
    for name in STAGES:
        row = by_stage.get(name, {})
        success = row.get('succeeded_at')
        result[name] = {
            'processed': row.get('processed', 0),
            'changed': row.get('changed', 0),
            'errors': row.get('errors', 0),
            'skip_reason': row.get('skip_reason') if enabled else 'disabled',
            'last_success': success.isoformat() if success else None,
        }
    return result


def pending(conn: Connection, run_ids: list[int] | None = None) -> list[str]:
    rows = conn.execute(
        """
        select stage, sum(changed) from decision_nights n join dream_runs r on r.id = n.run_id
        where r.finished_at is not null and r.recapped_at is null
          and (%s::bigint[] is null or r.id = any(%s)) and n.changed > 0
        group by stage
        """,
        (run_ids, run_ids),
    ).fetchall()
    changes = dict(rows)
    if not changes:
        return []
    return ['decisions: ' + ', '.join(f'{name} {changes[name]}' for name in STAGES if name in changes)]
