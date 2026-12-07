"""The MCP tools as plain functions over a connection: lessons for a place, episode search, and remember."""

from datetime import date

import psycopg

from brain_dongle import embed, episodes, prime, search

LESSON_CHARS = 12000
SNIPPET = 300
# Home search asks the database for rows whose project merely contains the prefix, then keeps the whole-folder
# matches. `text_search` returns up to this many; `hybrid` takes 50 per side whatever the limit. A look-alike such as
# `acme/webby` for `acme/web` passes the prefilter, so enough of them can crowd out home rows and under-fill `limit`.
HOME_FETCH = 100
MAX_REMEMBER = 1000
SCOPES = ('global', 'repo', 'org', 'language')


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def lessons_for(
    conn: psycopg.Connection,
    *,
    cwd: str,
    remote: str | None = None,
    language: str | None = None,
    limit: int = 25,
    tool: str = 'mcp',
) -> str:
    """Live lessons for a working directory (and optionally a language), logged as an MCP serve."""
    cwd = cwd.strip()
    where = prime.place(cwd, remote)
    served = prime.pick(conn, where, limit=_clamp(limit, 1, 50), max_chars=LESSON_CHARS, language=language)
    prime.log(conn, tool=tool, via='mcp', where=where, served=served)
    return prime.text(where, served) or f'no live lessons for {prime.label(where) or "this place"}'


def _snippet(text: str | None) -> str:
    return (text or '')[:SNIPPET]


def _home_prefix(cwd: str | None, remote: str | None) -> str | None:
    """The whole-folder path prefix (lower case, `~` for the home dir) under which a project is this caller's own.

    The repo root is `cwd` with any `/.claude/worktrees/...` part cut off, then cut just after its last folder equal
    to the repo name (the remote's, else the cut cwd's own last folder), or the whole cut `cwd` when none is. With a
    remote whose owner equals the root's parent folder, that parent is home too. None when the root is not a repo:
    `/`, `~`, or fewer than two folders below `~` (like `~/code`). Folder names elsewhere never count.
    """
    if not cwd:
        return None
    path = episodes._project(cwd.strip().rstrip('/')) or ''
    tree = path.lower().find('/.claude/worktrees')
    if tree >= 0:
        path = path[:tree]
    folders = path.split('/')
    repo = prime.place(path, remote).repo
    cut = len(folders)
    if repo:
        for i in range(len(folders) - 1, 0, -1):
            if folders[i].lower() == repo:
                cut = i + 1
                break
    folders = folders[:cut]
    if not _is_repo_root(folders):
        return None
    if remote and remote.strip() and len(folders) >= 2:
        owners = prime.place('', remote).orgs
        if owners and owners[0] == folders[-2].lower() and _is_repo_root(folders[:-1]):
            folders = folders[:-1]
    return '/'.join(folders).lower()


def _is_repo_root(folders: list[str]) -> bool:
    """False for `/`, `~` and `~/code`: a root holding other people's codebases is no repo."""
    if folders[0] == '~':
        return len(folders) >= 3
    return len(folders) >= 2


def _is_home(project: str | None, prefix: str | None) -> bool:
    if prefix is None:
        return False
    path = (project or '').lower()
    return path == prefix or path.startswith(prefix + '/')


def _ranked(
    conn: psycopg.Connection,
    embedder: embed.Embedder | None,
    embed_model: str | None,
    query: str,
    filters: episodes.Filters,
    limit: int,
) -> tuple[list[search.Hit], bool]:
    """Hits, and whether the embedder failed and text search stood in."""
    if embedder is not None and embed_model:
        try:
            return search.hybrid(conn, query, filters, limit, embedder, embed_model), False
        except embed.EmbedError:
            return search.text_search(conn, query, filters, limit), True
    return search.text_search(conn, query, filters, limit), False


def search_episodes(
    conn: psycopg.Connection,
    embedder: embed.Embedder | None,
    embed_model: str | None,
    *,
    query: str,
    cwd: str | None = None,
    remote: str | None = None,
    wide: bool = False,
    project: str | None = None,
    since: str | None = None,
    corrected: bool = False,
    limit: int = 10,
) -> str:
    """Search episodes. Stays home unless `wide`: only projects at or under the caller's repo root match.

    Home search runs once per home prefix with the prefix as the project substring (so the database narrows it before
    the ranking cut), keeps hits whose project is the prefix or under it by whole folders, then takes `limit`.
    Wide search marks every hit outside the caller's place `[other codebase: <project>]`.
    """
    cwd = (cwd or '').strip() or None
    since_date: date | None = None
    if since:
        try:
            since_date = date.fromisoformat(since)
        except ValueError:
            return f'since must be YYYY-MM-DD, got {since!r}'
    if not wide and not cwd:
        return 'search needs cwd (your working directory) to stay in this codebase; or set wide=true to search all'
    limit = _clamp(limit, 1, 25)
    home = _home_prefix(cwd, remote)
    if not wide and home is None:
        return f"{cwd} is not a repo directory: pass the repo's directory as cwd, or set wide=true to search all"
    if wide:
        hits, fallback = _ranked(
            conn, embedder, embed_model, query, episodes.Filters(project or None, since_date, corrected), limit
        )
    else:
        found, fallback = _ranked(
            conn, embedder, embed_model, query, episodes.Filters(home, since_date, corrected), HOME_FETCH
        )
        # `_ranked` already orders ties newest first, as the CLI does
        hits = [
            h
            for h in found
            if _is_home(h.row.project, home) and (not project or project.lower() in (h.row.project or '').lower())
        ][:limit]
    note = '(embedder unavailable; text search only)\n' if fallback else ''
    if not hits:
        return f'{note}no episodes match'
    ids = [h.row.id for h in hits]
    finals = dict(conn.execute('select id, final_text from episodes where id = any(%s)', (ids,)).fetchall())
    blocks = []
    for hit in hits:
        row = hit.row
        day = row.started_at.strftime('%Y-%m-%d') if row.started_at else '-'
        mark = ''
        if wide and not _is_home(row.project, home):
            mark = f'[other codebase: {row.project or "-"}]\n'
        blocks.append(
            f'{mark}episode {row.id} {day} {row.project or "-"}\n'
            f'ask: {_snippet(row.ask_text)}\nfinal: {_snippet(finals.get(row.id))}'
        )
    return note + '\n\n'.join(blocks)


def _storable(value: str) -> bool:
    """False for a NUL or a lone surrogate: valid in a JSON string, but Postgres text holds neither."""
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return False
    return '\x00' not in value


def _scope(scope: str | None, where: prime.Place) -> tuple[str | None, str | None] | str:
    """(type, value) for a stated scope, or an error string."""
    if scope is None or not scope.strip():
        return None, None
    kind, colon, value = scope.strip().partition(':')
    value = value.strip()
    if kind not in SCOPES or (kind == 'global' and colon):
        return f'scope must be global, repo, org, repo:<name>, org:<name> or language:<name>, got {scope!r}'
    if kind == 'global':
        return 'global', None
    if colon and not value:
        return f'scope {kind}: needs a name'
    if not colon:
        if kind == 'language':
            return 'scope language needs a name: language:<name>'
        found = where.repo if kind == 'repo' else (where.orgs[0] if where.orgs else None)
        if not found:
            return f'no {kind} found for this place; pass cwd or git_remote, or use {kind}:<name>'
        value = found
    return kind, value


def remember(
    conn: psycopg.Connection,
    *,
    text: str,
    cwd: str | None = None,
    remote: str | None = None,
    scope: str | None = None,
    tool: str | None = None,
    host: str | None = None,
) -> str:
    """Queue a remembered rule for the nightly dream. Returns the saved id or an error string; errors write nothing."""
    cwd = (cwd or '').strip() or None
    for value in (text, cwd, remote, scope, tool, host):
        if value is not None and not _storable(value):
            return 'a field holds a character the database cannot store'
    text = text.strip()
    if not text:
        return 'nothing to remember: text is empty'
    if len(text) > MAX_REMEMBER:
        return f'text is {len(text)} characters; the limit is {MAX_REMEMBER}'
    where = prime.place(cwd, remote) if cwd else prime.place('', remote)
    stated = _scope(scope, where)
    if isinstance(stated, str):
        return stated
    scope_type, scope_value = stated
    row = conn.execute(
        'insert into remembered (text, scope_type, scope_value, tool, host, cwd, repo) values (%s, %s, %s, %s, %s, %s, %s)'
        ' returning id',
        (text, scope_type, scope_value, tool, host, cwd or None, where.repo if cwd else None),
    ).fetchone()
    assert row is not None
    return f'saved (#{row[0]}); braindongle files it tonight as a candidate lesson'
