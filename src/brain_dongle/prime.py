"""Pick the lessons a session starting in a place should get, format them, and log the serve."""

from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb

from brain_dongle.commands.show import clean
from brain_dongle.reflect import repo_name

MAX_LESSONS = 10
MAX_CHARS = 3200
GLOBAL_KINDS = ('preference', 'behavior', 'workflow')


@dataclass(frozen=True)
class Place:
    cwd: str
    repo: str | None
    orgs: tuple[str, ...]


@dataclass(frozen=True)
class Served:
    id: int
    kind: str
    rule: str
    scope_type: str
    scope_value: str | None
    support: int


def _remote_parts(remote: str) -> list[str]:
    text = remote.strip().rstrip('/')
    if '://' in text:
        scheme, _, rest = text.partition('://')
        if scheme.lower() != 'file':
            rest = rest.partition('/')[2]
        text = rest
    else:
        colon, slash = text.find(':'), text.find('/')
        if colon >= 0 and (slash < 0 or colon < slash):
            text = text[colon + 1 :]
    return [p for p in text.split('/') if p]


def place(cwd: str, remote: str | None) -> Place:
    """Where a session starts: the repo and the org-like names (remote path first, then cwd folders) around it."""
    repo: str | None = None
    orgs: list[str] = []
    parts = _remote_parts(remote) if remote and remote.strip() else []
    if parts:
        repo = parts[-1].removesuffix('.git') or None
        orgs.extend(reversed(parts[:-1]))
    if repo is None:
        repo = repo_name(cwd)
    folders = [p for p in cwd.strip().rstrip('/').split('/') if p]
    orgs.extend(p for p in reversed(folders[:-1][-2:]) if p != '~')
    seen: dict[str, None] = {}
    for org in orgs:
        seen.setdefault(org.lower(), None)
    return Place(cwd, repo.lower() if repo else None, tuple(seen))


_PICK = """
select l.id, l.kind, l.rule, l.scope_type, l.scope_value,
       (select count(*) from lesson_evidence e where e.lesson_id = l.id and e.stance = 'support') as support
from lessons l
where l.status = 'live' and (
    (l.scope_type = 'repo' and lower(l.scope_value) = %(repo)s::text)
    or (l.scope_type = 'org' and lower(l.scope_value) = any(%(orgs)s::text[]))
    or (l.scope_type = 'global' and l.kind = any(%(kinds)s::text[]))
    or (l.scope_type = 'language' and lower(l.scope_value) = lower(%(language)s::text)
        and l.kind = any(%(kinds)s::text[]))
)
order by case l.scope_type when 'repo' then 0 when 'org' then 1 when 'language' then 2 else 3 end,
         support desc, l.id desc
"""


def line(s: Served) -> str:
    scope = s.scope_type if not s.scope_value else f'{s.scope_type}:{s.scope_value}'
    return f'- #{s.id} [{clean(scope)}] {clean(s.rule)}'


def pick(
    conn: psycopg.Connection,
    where: Place,
    *,
    limit: int = MAX_LESSONS,
    max_chars: int = MAX_CHARS,
    language: str | None = None,
) -> list[Served]:
    """Live lessons that apply to `where`, nearest scope first, within the count and character budget."""
    rows = conn.execute(
        _PICK, {'repo': where.repo, 'orgs': list(where.orgs), 'kinds': list(GLOBAL_KINDS), 'language': language}
    ).fetchall()
    out: list[Served] = []
    used = 0
    for row in rows:
        if len(out) >= limit:
            break
        s = Served(*row)
        cost = len(line(s)) + 1
        if used + cost > max_chars:
            continue
        out.append(s)
        used += cost
    return out


def label(where: Place) -> str:
    return where.repo or where.cwd


def text(where: Place, served: list[Served]) -> str:
    if not served:
        return ''
    header = f"Ryan's lessons for {clean(label(where))} (from braindongle; cite #id when one shapes your answer):"
    return '\n'.join([header, *(line(s) for s in served)])


def log(
    conn: psycopg.Connection,
    *,
    tool: str,
    via: str,
    where: Place,
    served: list[Served],
    session_id: str | None = None,
    host: str | None = None,
) -> int:
    """Write one `serves` row and a `serve_lessons` row per lesson, in one transaction. Returns the serve id."""
    with conn.transaction():
        row = conn.execute(
            'insert into serves (tool, via, source_session_id, host, cwd, repo) values (%s, %s, %s, %s, %s, %s)'
            ' returning id',
            (tool, via, session_id, host, where.cwd, where.repo),
        ).fetchone()
        assert row is not None
        serve_id: int = row[0]
        for position, s in enumerate(served, 1):
            conn.execute(
                'insert into serve_lessons (serve_id, lesson_id, position, lesson_snapshot) values (%s, %s, %s, %s)',
                (
                    serve_id,
                    s.id,
                    position,
                    Jsonb({'kind': s.kind, 'rule': s.rule, 'scope_type': s.scope_type, 'scope_value': s.scope_value}),
                ),
            )
    return serve_id
