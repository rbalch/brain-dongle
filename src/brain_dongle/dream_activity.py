"""Read recent lesson changes in the viewer's snapshot. Keep source text out of plain frames."""

from datetime import datetime
from pathlib import PurePosixPath
from typing import NamedTuple

from psycopg import Connection
from psycopg.rows import dict_row

from brain_dongle import decision_advice, episodes, lessons, practice_scope, prime
from brain_dongle.dreamer import Frame, Row, clean

_MAX_EVIDENCE = 50
_ACTIONS = {
    'new': 'New',
    'reinforce': 'Reinforced',
    'narrow': 'Narrowed',
    'replace': 'Replaced',
    'promote': 'Promoted',
    'edit': 'Manual edit',
    'kill': 'Manual veto',
    'rescope': 'Rescoped',
    'demote': 'Demoted',
    'hold': 'Held',
}


class Change(NamedTuple):
    id: int
    at: datetime
    action: str
    lesson_id: int
    episode_id: int | None
    detail: str | None
    rule: str
    kind: str
    scope: str
    value: str | None
    status: str


# An episode and the next human message must trace back to their own user turns
# in the same session. A missing or ambiguous next message never supplies a reply.
_EVIDENCE = """
    with recent as (
        select * from lesson_evidence where lesson_id=%s
        order by (episode_id=%s) desc, (verdict='rejected') desc nulls last, episode_id desc limit %s
    )
    select v.episode_id, v.stance, v.verdict, left(v.why, 240) as why,
           case when length(e.project)<=4096 then e.project end as project,
           case when length(s.host)<=240 then s.host end as host,
           case when length(s.source)<=240 then s.source end as source,
           case when length(s.cwd)<=4096 then s.cwd end as cwd, left(s.git_branch, 240) as branch,
           left(e.ask_text, 400) as ask, left(e.final_text, 400) as answer, left(n.ask_text, 400) as reply,
           left(t.text, 8192) as raw_ask, left(nt.text, 8192) as raw_reply,
           case when s.meta is null then '{}'::jsonb when length(s.meta::text)<=16384 then s.meta end as meta,
           sf.rel_path as session_path, f.rel_path as ask_path, a.rel_path as answer_path, nf.rel_path as reply_path,
           t.raw->'client_id' as ask_client, a.client_id as answer_client, nt.raw->'client_id' as reply_client,
           t.role='user' and t.session_id=s.id and t.seq=e.first_seq and t.source=s.source
           and f.host=s.host and f.source=s.source and sf.host=s.host and sf.source=s.source
           and s.parent_session_id is null and s.meta->>'parent_source_session_id' is null
           and (e.final_text is null or a.linked)
           and (n.id is null or (
                n.prev_episode_id=e.id and n.project=e.project and n.first_seq>e.last_seq
                and nt.role='user' and nt.session_id=s.id and nt.seq=n.first_seq and nt.source=s.source
                and nf.host=s.host and nf.source=s.source
           )) as linked
    from recent v
    left join episodes e on e.id=v.episode_id
    left join sessions s on s.id=e.session_id
    left join file_versions sf on sf.id=s.file_version_id
    left join turns t on t.id=e.ask_turn_id
    left join file_versions f on f.id=t.file_version_id
    left join lateral (
        select af.rel_path, t.raw->'client_id' as client_id,
               t.text=e.final_text and t.source=s.source and af.host=s.host and af.source=s.source as linked
        from turns t join file_versions af on af.id=t.file_version_id
        where e.final_text is not null and t.session_id=s.id and t.seq between e.first_seq and e.last_seq
        and t.role='assistant' and t.text<>''
        order by t.seq desc,t.id desc limit 1
    ) a on true
    left join episodes n on n.session_id=s.id and n.seq=e.seq+1
    left join turns nt on nt.id=n.ask_turn_id
    left join file_versions nf on nf.id=nt.file_version_id
    order by (v.episode_id=%s) desc, (v.verdict='rejected') desc nulls last, v.episode_id desc
    limit %s
"""


def _same_scope(conn: Connection, change: Change, sources: list[dict], total: int) -> bool:
    if change.value and len(change.value) > 4096:
        return False
    if change.scope == 'global':
        return change.kind in prime.GLOBAL_KINDS and change.value is None
    # Hidden origins can still disprove a repo or client boundary.
    places = [(row['host'], row['project'], row['cwd']) for row in sources]
    if total > _MAX_EVIDENCE:
        places = conn.execute(
            """select distinct s.host, e.project, s.cwd from lesson_evidence v
               join episodes e on e.id=v.episode_id join sessions s on s.id=e.session_id
               where v.lesson_id=%s limit %s""",
            (change.lesson_id, _MAX_EVIDENCE + 1),
        ).fetchall()
        if len(places) > _MAX_EVIDENCE:
            return False
    origins = set()
    for host, project, cwd in places:
        if not host or not project or not cwd or episodes._project(cwd) != project:
            return False
        boundary = decision_advice._boundary(change.scope, change.value, project)
        if boundary is None:
            return False
        if (
            change.scope == 'repo'
            and change.value
            and change.value.startswith('/')
            and PurePosixPath(change.value) != PurePosixPath(cwd)
        ):
            return False
        # Use the full source path even when the display shortens a home directory to ~.
        raw = decision_advice._boundary(change.scope, boundary.name, cwd)
        if raw is None:
            return False
        origins.add((host, raw))
    return len(origins) == 1


def _verified(conn: Connection, change: Change, sources: list[dict], total: int) -> bool:
    if not sources:
        return False
    by_id = {row['episode_id']: row for row in sources}
    if len(by_id) != len(sources) or len(sources) != min(total, _MAX_EVIDENCE):
        return False
    if change.episode_id is not None:
        # A replacement points at the successor's episode. Don't borrow that evidence.
        if change.action not in ('new', 'reinforce', 'narrow', 'promote'):
            return False
        expected = 'contradict' if change.action == 'narrow' else 'support'
        if by_id.get(change.episode_id, {}).get('stance') != expected:
            return False
    elif change.action in ('new', 'reinforce', 'narrow', 'replace'):
        return False

    for source in sources:
        project = source['project']
        if not source['linked'] or not source['host'] or not source['source']:
            return False
        if decision_advice._place(project) is None or episodes._project(source['cwd']) != project:
            return False
        meta = source['meta']
        if not isinstance(meta, dict) or not practice_scope.consistent(source['source'], meta, source['cwd']):
            return False
        fields = [field for field in ('ask', 'answer', 'reply') if source[field] is not None]
        if not practice_scope.same_transcript(source['session_path'], *(source[f'{field}_path'] for field in fields)):
            return False
        if not practice_scope.same_client(meta.get('client_id'), *(source[f'{field}_client'] for field in fields)):
            return False
        for field in ('ask', 'reply'):
            actual = episodes.is_ask(source['raw_' + field])
            if source[field] != (actual[:400] if actual else None):
                return False
    return _same_scope(conn, change, sources, total)


def _details(conn: Connection, change: Change, counts: lessons.Sightings) -> list[str]:
    with conn.cursor(row_factory=dict_row) as cur:
        sources = cur.execute(
            _EVIDENCE, (change.lesson_id, change.episode_id, _MAX_EVIDENCE, change.episode_id, _MAX_EVIDENCE + 1)
        ).fetchall()
    event = (
        f'Event episode #{change.episode_id}' if change.episode_id is not None else 'No linked episode for this event'
    )
    totals = ', '.join(
        [
            lessons.count(counts.episodes, 'episode'),
            lessons.count(counts.sessions, 'session'),
            lessons.count(counts.days, 'day'),
        ]
    )
    lines = [event, 'Lesson evidence · ' + totals + ' qualify']
    total = counts.episodes + counts.rejected + counts.contradicts
    if not _verified(conn, change, sources, total):
        return [*lines, 'Source unavailable']
    if len(sources) < total:
        lines.append(f'Showing {len(sources)} of {total} examples. Event and rejected examples first.')
    if change.detail and (change.episode_id is not None or change.action == 'hold'):
        lines.insert(1, 'Event reason · ' + clean(change.detail))
    for source in sources:
        stance = 'Contradicting' if source['stance'] == 'contradict' else 'Supporting'
        if source['verdict'] == 'rejected':
            stance = 'Rejected'
        lines.extend(
            [
                '',
                f'{stance} · Episode #{source["episode_id"]} · {clean(source["source"])} on {clean(source["host"])}',
                f'Folder · {clean(source["cwd"])}   Branch · {clean(source["branch"])}',
                'Human ask · ' + clean(source['ask'], 400),
            ]
        )
        if source['answer']:
            lines.append('Agent · ' + clean(source['answer'], 400))
        if source['reply']:
            lines.append('Human reply · ' + clean(source['reply'], 400))
        if source['verdict']:
            lines.append(f'Judge · {clean(source["verdict"])} · {clean(source["why"])}')
    return lines


def read(conn: Connection, *, plain: bool) -> Frame:
    run = conn.execute('select started_at from dream_runs order by started_at desc, id desc limit 1').fetchone()
    if not run:
        return Frame(['No runs yet'], [])
    heading = [f'Since {run[0].astimezone():%Y-%m-%d %H:%M:%S}  ·  Includes manual changes']
    events = conn.execute(
        """select e.id, e.at, e.action, l.id, e.episode_id, case when not %s then left(e.detail, 240) end,
                  left(l.rule, 240), l.kind, l.scope_type, left(l.scope_value, 4097), l.status
           from lesson_events e join lessons l on l.id=e.lesson_id
           where e.at >= %s order by e.at desc, e.id desc limit 5""",
        (plain, run[0]),
    ).fetchall()
    if not events:
        return Frame([*heading, 'No changes yet'], [])
    changes = [Change(*event) for event in events]
    sightings = lessons.sightings_many(conn, [change.lesson_id for change in changes])
    rows = []
    for change in changes:
        lesson = change.lesson_id
        counts = sightings[lesson]
        action = _ACTIONS.get(change.action, 'Unknown')
        # Legacy scopes can contain full source paths. Display the place name only.
        place = lessons.place_value(change.scope, change.value)
        scope = change.scope if change.scope == 'global' else f'{change.scope} {clean(place)}'
        lines = [
            f'{change.at.astimezone():%m-%d %H:%M}  {action:<11} #{lesson}  {clean(change.rule)}',
            f'{clean(change.status):<9}  {counts.episodes} supporting  {counts.rejected} rejected  {clean(scope)}',
        ]
        details = [] if plain else _details(conn, change, counts)
        rows.append(Row(change.id, lines, details))
    return Frame(heading, rows)
