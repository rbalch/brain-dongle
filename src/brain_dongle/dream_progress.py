"""Small, replaceable worker reports. Keep model output and stored errors out."""

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

import psycopg
from psycopg.types.json import Jsonb

if TYPE_CHECKING:
    from brain_dongle.dream import Result


@dataclass
class Progress:
    conn: psycopg.Connection
    result: 'Result'
    cutoff: datetime | None
    stage: str = ''
    waiting: str | None = None
    planned: int | None = None
    queued: int = 0
    extra_failures: int = 0
    decisions: int = 0
    recent: dict[str, dict[str, Any]] = field(default_factory=dict)
    due: float = 0

    def advice_complete(self, changed: int, errors: int) -> None:
        self.decisions += 1
        self.extra_failures += errors

    def _step(self, stage: str) -> None:
        r = self.result
        count = {
            'catch_up': r.new + r.reinforced + r.narrowed + r.replaced,
            'notes': r.remembered_filed,
            'judging': r.promoted + r.held,
            'reflection': r.reflected,
            'decision': self.decisions,
        }[stage]
        self.recent[stage] = {'at': datetime.now(UTC).isoformat(), 'stage': stage, 'count': count}

    def report(
        self,
        in_flight: int = 0,
        *,
        stage: str | None = None,
        wait: str | None = None,
        reason: str | None = None,
        force: bool = False,
    ) -> None:
        r = self.result
        final = r.status != 'running'
        changed = stage is not None or wait != self.waiting
        if stage and self.stage:
            # A short stage may finish before its next scheduled report.
            self._step(self.stage)
        self.stage = stage or self.stage
        self.waiting = wait
        now = time.monotonic()
        if not (changed or wait or final or force) and now < self.due:
            return
        self.due = now + 5
        # The caller uses autocommit. Never leave a failed report in its transaction
        # or change the timeouts of the next worker query.
        try:
            with self.conn.transaction():
                self.conn.execute("set local lock_timeout = '30ms'")
                self.conn.execute("set local statement_timeout = '150ms'")
                failures = r.episodes_failed + r.remembered_failed + self.extra_failures
                if self.stage == 'decision':
                    row = self.conn.execute(
                        'select sum(processed), sum(errors) from decision_nights where run_id = %s',
                        (r.run_id,),
                    ).fetchone()
                    if row and row[0] is not None:
                        self.decisions = row[0]
                        failures += row[1]
                self._step(self.stage)
                snapshot = {
                    'stage': self.stage,
                    'wait': wait,
                    'reason': reason,
                    'final': final,
                    'cutoff': self.cutoff.isoformat() if self.cutoff else None,
                    'planned': self.planned,
                    'processed': r.reflected,
                    'screen_skipped': r.screen_skipped,
                    'queued': self.queued,
                    'in_flight': in_flight,
                    'unresolved': (self.planned or 0) - self.queued - in_flight - r.reflected,
                    'corrections': r.corrections,
                    'new': r.new,
                    'reinforced': r.reinforced,
                    'narrowed': r.narrowed,
                    'replaced': r.replaced,
                    'promoted': r.promoted,
                    'held': r.held,
                    'failed': failures,
                    'notes': r.remembered_filed,
                    'recent': list(reversed(self.recent.values()))[:4],
                }
                self.conn.execute(
                    'update dream_runs set reported_at = clock_timestamp(), progress = %s where id = %s',
                    (Jsonb(snapshot), r.run_id),
                )
        except (psycopg.Error, TypeError, ValueError, OverflowError):
            # This report is optional, including when upgrading from a previous schema.
            return
