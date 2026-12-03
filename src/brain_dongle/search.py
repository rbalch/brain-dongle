"""Search over episodes: Postgres full-text, pgvector cosine, and their blend (M2)."""

from dataclasses import dataclass
from typing import LiteralString, cast

import psycopg
from psycopg import sql

from brain_dongle import embed, episodes

PER_SIDE = 50
RRF_K = 60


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


def vector_search(
    conn: psycopg.Connection, query_vec: list[float], model: str, filters: episodes.Filters, limit: int
) -> list[Hit]:
    """Episodes with a vector for `model`, nearest first (`rank` is the cosine distance), then newest."""
    cond, params = episodes.filter_sql(filters)
    found = conn.execute(
        sql.SQL(
            'select e.id, e.started_at, s.source, s.host, e.project, e.turns, e.tool_calls, e.corrections,'
            ' e.ask_text, m.embedding OPERATOR(public.<=>) %s::public.halfvec'
            ' from episodes e join sessions s on s.id = e.session_id'
            ' join embeddings m on m.text_sha256 = e.embed_sha256 and m.model = %s where {}'
            ' order by m.embedding OPERATOR(public.<=>) %s::public.halfvec, e.started_at desc nulls last, e.id desc'
            ' limit %s'
        ).format(sql.SQL(cast(LiteralString, cond))),
        [embed.halfvec_literal(query_vec), model, *params, embed.halfvec_literal(query_vec), limit],
    ).fetchall()
    return [Hit(episodes.EpisodeRow(*row[:9]), float(row[9]), 'vec') for row in found]


def hybrid(
    conn: psycopg.Connection,
    query: str,
    filters: episodes.Filters,
    limit: int,
    embedder: embed.Embedder,
    model: str,
) -> list[Hit]:
    """Reciprocal-rank fusion of the top 50 text and top 50 vector hits; `rank` is the fused score.

    Raises `embed.EmbedError` when the query cannot be embedded.
    """
    query_vec = embedder.embed([embed.query_text(query)])[0]
    text = text_search(conn, query, filters, PER_SIDE)
    near = vector_search(conn, query_vec, model, filters, PER_SIDE)
    scores: dict[int, float] = {}
    rows: dict[int, episodes.EpisodeRow] = {}
    sides: dict[int, set[str]] = {}
    for hits in (text, near):
        for position, hit in enumerate(hits, start=1):
            ep = hit.row.id
            scores[ep] = scores.get(ep, 0.0) + 1 / (RRF_K + position)
            rows[ep] = hit.row
            sides.setdefault(ep, set()).add(hit.side)

    def order(ep: int) -> tuple[float, bool, float, int]:
        started = rows[ep].started_at
        return (-scores[ep], started is None, -started.timestamp() if started else 0.0, -ep)

    fused = sorted(scores, key=order)[:limit]
    return [Hit(rows[ep], scores[ep], 'both' if len(sides[ep]) == 2 else next(iter(sides[ep]))) for ep in fused]
