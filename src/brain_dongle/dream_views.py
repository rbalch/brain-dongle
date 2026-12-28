"""Format one run consistently on Watch and Morning, including legacy and interrupted rows."""

from datetime import datetime, timedelta
from typing import Any

from brain_dongle.dreamer import Frame, Row, batch, clean

STAGES = {
    'catch_up': ('Catch-up', 'merges'),
    'notes': ('Saved notes', 'filed'),
    'judging': ('Judging', 'judged'),
    'reflection': ('Reflection', 'processed'),
    'decision': ('Decision', 'completed'),
}
FAILURES = {
    'model': 'Model request',
    'embedding': 'Embedding request',
    'interrupted': 'Interrupted',
    'error': 'Worker error',
}
Run = dict[str, Any]


def _time(value: datetime | str | None) -> str:
    try:
        if isinstance(value, str):
            value = datetime.fromisoformat(value[:50])
        if isinstance(value, datetime) and value.tzinfo:
            return value.astimezone().strftime('%Y-%m-%d %H:%M:%S')
    except (ValueError, OverflowError, OSError):
        pass
    return 'unknown'


def _number(value: object) -> int | None:
    return value if type(value) is int and 0 <= value <= 2**63 - 1 else None


def _stage(value: object) -> tuple[str, str]:
    return STAGES.get(value if isinstance(value, str) else '', ('Unknown stage', 'items'))


def _progress(run: Run) -> Run:
    p = run['progress']
    if run['reported_at'] and isinstance(p, dict) and _number(p.get('processed')) is not None:
        return p
    return {}


def _totals(run: Run) -> Run:
    p = _progress(run)
    if run['status'] == 'running' or run['interrupted']:
        return p
    totals = {
        'processed': run['reflected'],
        'corrections': run['corrections'],
        'failed': run['episodes_failed'],
        **{key: run['lessons_' + key] for key in ('new', 'reinforced', 'narrowed', 'replaced')},
    }
    if p.get('final') is True:
        # Extra counts only belong to the completed run if the final report succeeded.
        return p | totals | {'failed': max(totals['failed'], _number(p.get('failed')) or 0)}
    if run['status'] == 'failed' and not any(totals.values()):
        return {}
    return totals


def _result(run: Run, counts: Run) -> str:
    if run['interrupted']:
        return 'Failed · Interrupted · last known'
    reason = counts.get('reason')
    if run['status'] == 'stopped':
        return 'Stopped · ' + (reason if reason in ('time', 'limit') else 'reason unknown')
    if run['status'] == 'failed':
        return 'Failed · ' + (FAILURES.get(reason, 'unknown') if isinstance(reason, str) else 'unknown')
    return 'OK' if run['status'] == 'ok' else 'Running'


def _counts(counts: Run) -> list[str]:
    def n(key):
        value = _number(counts.get(key))
        return value if value is not None else '?'

    if not counts:
        return ['Counts unknown']
    processed = counts['processed']
    planned = _number(counts.get('planned'))
    skips = _number(counts.get('screen_skipped'))
    lines = [batch(processed, planned, skips if skips is not None and skips <= processed else None)]
    if planned is not None:
        lines.append(f'{n("in_flight")} in flight    {n("queued")} queued    {n("unresolved")} unresolved')
    notes = f'{n("notes")} notes filed    ' if 'notes' in counts else ''
    lines.extend(
        [
            f'{notes}{n("corrections")} corrections    {n("failed")} failed attempts',
            f'{n("new")} new    {n("reinforced")} reinforced    {n("narrowed")} narrowed    {n("replaced")} replaced',
        ]
    )
    if 'promoted' in counts:
        lines.append(f'{n("promoted")} promoted    {n("held")} held')
    return lines


def _model(run: Run) -> str:
    return f'Model  {clean(run["model"], 80)}    Prompt  {clean(run["prompt_version"], 48)}'


def watch(run: Run | None, now: datetime) -> Frame:
    if not run:
        return Frame(['No runs yet'], [])
    counts = _totals(run)
    p = _progress(run)
    status = _result(run, counts)
    if run['status'] == 'running':
        if not p:
            status += ' · Progress unavailable'
        elif now - run['reported_at'] >= timedelta(seconds=90):
            status = 'No recent update · last known'
        elif p.get('wait') == 'spark':
            status = 'Waiting for the Spark'
        elif p.get('wait') == 'metrics':
            status = 'Metrics unavailable'
    stage = '   ' + _stage(p.get('stage'))[0] if p else ''
    timing = 'Start   ' + _time(run['started_at'])
    if p.get('cutoff'):
        timing += '    Cutoff  ' + _time(p['cutoff'])
    report = 'Report  ' + _time(run['reported_at'])
    if run['finished_at']:
        report += '    Finish  ' + _time(run['finished_at'])
    heading = [f'Run #{run["id"]}   {status}{stage}', _model(run), timing, report, '']
    lines = _counts(counts)
    recent = p.get('recent')
    if isinstance(recent, list):
        if recent:
            lines.append('Recent steps')
        for step in recent[:4]:
            if isinstance(step, dict) and _number(step.get('count')) is not None:
                label, unit = _stage(step.get('stage'))
                lines.append(f'{_time(step.get("at"))}    {label:<14} {step["count"]:>5} {unit}')
    return Frame(heading, [Row(run['id'], lines, heading[:4])])


def morning(runs: list[Run], metrics: tuple[int, int, int] | None) -> Frame:
    heading = ['Today   Queue and repeats unavailable']
    if metrics:
        ready, repeats, corrections = metrics
        heading = [f'Today   {ready} ready    Last 7 days   {repeats} repeats / {corrections} corrections']
    if not runs:
        return Frame([*heading, 'No finished runs yet'], [])
    heading += ['', '  Start              Finish              Result    Episodes']
    if any(run['interrupted'] for run in runs):
        heading[1] = 'Interrupted runs show last known counts or unknown.'
    rows = []
    for run in runs:
        counts = _totals(run)
        total = f'{counts["processed"]} processed' if counts else 'unknown'
        if run['interrupted'] and counts:
            total = f'{counts["processed"]} last known'
        start, finish = _time(run['started_at']), _time(run['finished_at'])
        result = 'OK' if run['status'] == 'ok' else run['status'].title()
        line = f'{start[:16]}   {finish[:16]}    {result:<7}   {total}'
        details = [
            f'Run #{run["id"]}   {_result(run, counts)}',
            _model(run),
            f'Start {start}   Finish {finish}',
            *_counts(counts),
        ]
        rows.append(Row(run['id'], [line], details))
    return Frame(heading, rows)
