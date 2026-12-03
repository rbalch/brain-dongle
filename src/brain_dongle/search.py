"""Search over episodes: Postgres full-text (M2)."""

from dataclasses import dataclass
from typing import LiteralString, cast

import psycopg
from psycopg import sql

from brain_dongle import episodes


@dataclass(frozen=True)
class Hit:
    row: episodes.EpisodeRow
    rank: float
    side: str = 'text'


def text_search(conn: psycopg.Connection, query: str, filters: episodes.Filters, limit: int) -> list[Hit]:
    """Episodes whose whole text matches `query` (web-search syntax), best rank first, then newest."""
    cond, params = episodes.filter_sql(filters)
    found = conn.execute(
        sql.SQL(
            'select e.id, e.started_at, s.source, s.host, e.project, e.turns, e.tool_calls, e.corrections,'
            ' e.ask_text, ts_rank_cd(e.search, q.q) from episodes e join sessions s on s.id = e.session_id,'
            " websearch_to_tsquery('english', %s) as q(q) where e.search @@ q.q and {}"
            ' order by ts_rank_cd(e.search, q.q) desc, e.started_at desc nulls last, e.id desc limit %s'
        ).format(sql.SQL(cast(LiteralString, cond))),
        [query, *params, limit],
    ).fetchall()
    return [Hit(episodes.EpisodeRow(*row[:9]), float(row[9])) for row in found]
