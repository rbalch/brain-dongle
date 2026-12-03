"""Episode vectors from an OpenAI-compatible embeddings server, cached by text hash."""

import hashlib
import http.client
import json
import math
import urllib.error
import urllib.request
from dataclasses import dataclass

import psycopg

DIMS = 2048
TRUNCATE_TOKENS = 8192
TEXT_MAX = 24000
HALFVEC_MAX = 65504
RESPONSE_MAX = 64 * 1024 * 1024
QUERY_PREFIX = 'Instruct: Given a search query, retrieve past work episodes that answer it\nQuery: '


@dataclass
class EmbedResult:
    embedded: int = 0
    cached: int = 0
    left: int = 0


class EmbedError(Exception):
    """A failed embeddings request. The message is never the response body."""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.result: EmbedResult | None = None


def document_text(ask_text: str, final_text: str | None) -> str:
    return (ask_text + '\n\n' + (final_text or '')).strip()[:TEXT_MAX]


def query_text(q: str) -> str:
    return QUERY_PREFIX + q


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def halfvec_literal(vector: list[float]) -> str:
    return '[' + ','.join(repr(v) for v in vector) + ']'


class Embedder:
    def __init__(self, url: str, model: str, timeout: float = 120) -> None:
        self.url = url
        self.model = model
        self.timeout = timeout

    def embed(self, texts: list[str]) -> list[list[float]]:
        payload = {'model': self.model, 'input': texts, 'dimensions': DIMS, 'truncate_prompt_tokens': TRUNCATE_TOKENS}
        request = urllib.request.Request(
            self.url + 'embeddings',
            data=json.dumps(payload).encode(),
            headers={'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read(RESPONSE_MAX + 1)
        except urllib.error.HTTPError as exc:
            raise EmbedError(f'HTTP {exc.code}') from None
        except urllib.error.URLError as exc:
            reason = exc.reason
            raise EmbedError(type(reason if isinstance(reason, BaseException) else exc).__name__) from None
        except (OSError, http.client.HTTPException) as exc:
            raise EmbedError(type(exc).__name__) from None
        if len(raw) > RESPONSE_MAX:
            raise EmbedError('bad response: too large')
        return _vectors(raw, len(texts))


def _vectors(raw: bytes, expected: int) -> list[list[float]]:
    try:
        body = json.loads(raw)
    except (ValueError, RecursionError):
        raise EmbedError('bad response: not JSON') from None
    data = body.get('data') if isinstance(body, dict) else None
    if not isinstance(data, list):
        raise EmbedError('bad response: no data list')
    if len(data) != expected:
        raise EmbedError(f'bad response: expected {expected} vectors, got {len(data)}')
    found: dict[int, list[float]] = {}
    for item in data:
        if not isinstance(item, dict):
            raise EmbedError('bad response: item is not an object')
        index, vector = item.get('index'), item.get('embedding')
        if type(index) is not int or not 0 <= index < expected or index in found:
            raise EmbedError('bad response: item without a valid index')
        if not isinstance(vector, list):
            raise EmbedError('bad response: item without an embedding')
        if len(vector) != DIMS or not all(type(v) in (int, float) for v in vector):
            raise EmbedError(f'bad response: embedding is not {DIMS} numbers')
        try:
            floats = [float(v) for v in vector]
        except OverflowError:
            raise EmbedError('bad response: embedding value out of range') from None
        if not all(math.isfinite(f) and abs(f) <= HALFVEC_MAX for f in floats):
            raise EmbedError('bad response: embedding value out of range')
        found[index] = floats
    return [found[i] for i in range(expected)]


@dataclass
class _Queued:
    sha: str
    text: str
    episodes: list[int]


def run(
    conn: psycopg.Connection, embedder: Embedder, model: str, *, batch: int = 32, limit: int | None = None
) -> EmbedResult:
    """Embed episodes whose text has no vector for `model`. A failure keeps the earlier batches."""
    have = {r[0] for r in conn.execute('select text_sha256 from embeddings where model = %s', (model,))}
    rows = conn.execute(
        'select id, ask_text, final_text, embed_sha256 from episodes order by started_at nulls last, id'
    ).fetchall()
    work: list[tuple[int, str, str]] = []
    for ep_id, ask, final, current in rows:
        text = document_text(ask, final)
        sha = text_sha256(text)
        if not (current == sha and sha in have):
            work.append((ep_id, text, sha))
    result = EmbedResult()
    queue: list[_Queued] = []
    queued: dict[str, _Queued] = {}
    sent = 0

    def mark(ids: list[int], sha: str) -> None:
        conn.execute('update episodes set embed_sha256 = %s where id = any(%s)', (sha, ids))

    def flush() -> None:
        nonlocal queue, queued
        if not queue:
            return
        items, queue, queued = queue, [], {}
        vectors = embedder.embed([q.text for q in items])
        with conn.transaction():
            for item, vector in zip(items, vectors, strict=True):
                conn.execute(
                    'insert into embeddings (text_sha256, model, embedding) values (%s, %s, %s::public.halfvec)'
                    ' on conflict do nothing',
                    (item.sha, model, halfvec_literal(vector)),
                )
                mark(item.episodes, item.sha)
                have.add(item.sha)
        result.embedded += len(items)
        result.cached += sum(len(q.episodes) - 1 for q in items)

    try:
        for ep_id, text, sha in work:
            if sha in have:
                mark([ep_id], sha)
                result.cached += 1
            elif sha in queued:
                queued[sha].episodes.append(ep_id)
            elif limit is None or sent < limit:
                item = _Queued(sha, text, [ep_id])
                queue.append(item)
                queued[sha] = item
                sent += 1
                if len(queue) >= batch:
                    flush()
        flush()
    except EmbedError as exc:
        result.left = len(work) - result.embedded - result.cached
        exc.result = result
        raise
    result.left = len(work) - result.embedded - result.cached
    return result
