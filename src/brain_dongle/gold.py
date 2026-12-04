"""The gold set: a fixed stratified sample of episodes, and Ryan's labels for them."""

import re
from collections.abc import Callable
from datetime import datetime, timedelta

import psycopg

PUSHBACK = re.compile(
    r"^\s*(no\b|nope|don't|do not|stop|wait|actually|i meant|that's not|not what|wrong|instead|why did you|undo|revert)",
    re.IGNORECASE,
)
SETTLE = timedelta(hours=24)


def draw(
    conn: psycopg.Connection, *, now: datetime, seed: int = 1, corrected: int = 20, pushback: int = 15, random: int = 15
) -> dict[str, int]:
    """Insert the sample rows; the same seed and data give the same draw. Returns the count per stratum."""
    rows = conn.execute(
        """
        select e.id, e.corrections, n.ask_text
        from episodes e
        left join episodes n on n.session_id = e.session_id and n.seq = e.seq + 1
        where n.id is not null or e.ended_at < %s
        order by md5(%s::text || ':' || e.id::text)
        """,
        (now - SETTLE, seed),
    ).fetchall()
    picked: list[tuple[int, str]] = []
    taken: set[int] = set()

    def take(stratum: str, limit: int, want: Callable[[int, str | None], bool]) -> None:
        count = 0
        for ep_id, corrections, next_ask in rows:
            if count >= limit:
                break
            if ep_id in taken or not want(corrections, next_ask):
                continue
            taken.add(ep_id)
            picked.append((ep_id, stratum))
            count += 1

    def pushed(next_ask: str | None) -> bool:
        return next_ask is not None and PUSHBACK.match(next_ask) is not None

    take('corrected', corrected, lambda c, _n: c > 0)
    take('pushback', pushback, lambda c, n: c == 0 and pushed(n))
    take('random', random, lambda c, n: c == 0 and not pushed(n))
    with conn.transaction():
        for position, (ep_id, stratum) in enumerate(picked, start=1):
            conn.execute(
                'insert into gold_sample (episode_id, stratum, position) values (%s, %s, %s)',
                (ep_id, stratum, position),
            )
    counts = {'corrected': 0, 'pushback': 0, 'random': 0}
    for _, stratum in picked:
        counts[stratum] += 1
    return counts


def save(
    conn: psycopg.Connection,
    episode_id: int,
    is_correction: bool,
    lesson: str | None,
    kind: str | None,
    *,
    pushback: bool = False,
) -> None:
    """Upsert one label. `is_correction` means a durable lesson; `pushback` says it came from pushback."""
    if pushback and not is_correction:
        raise ValueError('a pushback label needs a durable lesson')
    conn.execute(
        """
        insert into gold_labels (episode_id, is_correction, lesson, kind, pushback) values (%s, %s, %s, %s, %s)
        on conflict (episode_id) do update
        set is_correction = excluded.is_correction, lesson = excluded.lesson, kind = excluded.kind,
            pushback = excluded.pushback, labeled_at = now()
        """,
        (episode_id, is_correction, lesson, kind, pushback),
    )
