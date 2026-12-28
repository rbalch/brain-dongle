"""The lines of the Slack recap: what the last dreams changed in the lessons."""

from datetime import datetime, timedelta

import psycopg

from brain_dongle import decision_night, dream
from brain_dongle.alert import clean

MAX_LESSON_LINES = 30
ACTIONS = ('new', 'promote', 'reinforce', 'narrow', 'replace', 'edit', 'kill')
MAINTENANCE = ('rescope', 'demote')  # repair runs, not learning: the recap ignores them


def _scope(scope_type: str, scope_value: str | None) -> str:
    return clean(scope_type) + (f':{clean(scope_value)}' if scope_value else '')


def _dream_line(status: str, reflected: int, corrections: int, error: str | None) -> str:
    line = f'dream: reflected {reflected}, {corrections} corrections'
    if status == 'stopped':
        line += ', stopped at the window'
    elif status == 'failed':
        line += f', failed: {clean(error or "")}'
    return line


def lines(conn: psycopg.Connection, model: str, now: datetime) -> tuple[list[int], list[str]]:
    """(ids of the unrecapped finished runs, the recap lines). The lines are empty when nothing changed."""
    runs = conn.execute(
        'select id, started_at, status, reflected, corrections, error from dream_runs'
        ' where finished_at is not null and recapped_at is null order by started_at, id'
    ).fetchall()
    if not runs:
        return [], []
    ids = [r[0] for r in runs]
    rows = conn.execute(
        "select distinct lesson_id, action from lesson_events where at >= %s and action <> 'hold'", (runs[0][1],)
    ).fetchall()
    by_action: dict[str, set[int]] = {action: set() for action in ACTIONS}
    for lesson_id, action in rows:
        if action not in MAINTENANCE:
            by_action[action].add(lesson_id)
    info = {
        r[0]: r
        for r in conn.execute(
            'select l.id, l.status, l.kind, l.scope_type, l.scope_value, l.rule, l.supersedes_id,'
            " (select count(*) from lesson_evidence v where v.lesson_id = l.id and v.stance = 'support')"
            ' from lessons l where l.id = any(%s)',
            (sorted({lesson_id for lesson_id, action in rows if action not in MAINTENANCE}),),
        ).fetchall()
    }
    out: list[str] = []
    for lesson_id in sorted(by_action['new']):
        _, status, kind, scope_type, scope_value, rule, supersedes, _ = info[lesson_id]
        if supersedes is None:
            out.append(
                f'new {clean(status)} {clean(kind)} [{_scope(scope_type, scope_value)}] #{lesson_id}: {clean(rule)}'
            )
    for lesson_id in sorted(by_action['promote']):
        out.append(f'live now #{lesson_id}: {clean(info[lesson_id][5])}')
    for lesson_id in sorted(by_action['reinforce']):
        out.append(f'reinforced #{lesson_id} ({info[lesson_id][7]} episodes): {clean(info[lesson_id][5])}')
    for lesson_id in sorted(by_action['narrow']):
        _, _, _, scope_type, scope_value, rule, _, _ = info[lesson_id]
        out.append(f'narrowed #{lesson_id} to {_scope(scope_type, scope_value)}: {clean(rule)}')
    for lesson_id in sorted(by_action['replace']):
        successor = conn.execute(
            'select id, rule from lessons where supersedes_id = %s order by id limit 1', (lesson_id,)
        ).fetchone()
        if successor is None:
            out.append(f'replaced #{lesson_id}: {clean(info[lesson_id][5])}')
        else:
            out.append(f'replaced #{lesson_id} by #{successor[0]}: {clean(successor[1])}')
    for lesson_id in sorted(by_action['edit']):
        out.append(f'edited #{lesson_id}: {clean(info[lesson_id][5])}')
    for lesson_id in sorted(by_action['kill']):
        out.append(f'killed #{lesson_id}: {clean(info[lesson_id][5])}')
    decision_lines = decision_night.pending(conn, ids)
    if not out:
        return ids, decision_lines
    newest = max(runs, key=lambda r: (r[1], r[0]))
    head = _dream_line(newest[2], newest[3], newest[4], newest[5])
    shown = out[:MAX_LESSON_LINES]
    if len(out) > MAX_LESSON_LINES:
        shown.append(f'… and {len(out) - MAX_LESSON_LINES} more (bdongle lessons list)')
    repeats, corrections = dream.repeat_rate(conn, model, now - timedelta(days=7))
    return ids, [head, *shown, f'repeat corrections 7d: {repeats}/{corrections}', *decision_lines]
