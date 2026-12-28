"""Choose a varied set of recorded practice actions."""

import random
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from psycopg import Connection

from brain_dongle import practice_archive, practice_cases


@dataclass(frozen=True)
class Candidate:
    id: str
    host: str
    client: str | None
    tool: str | None
    project: str | None
    cwd: str | None
    command: str
    denied: bool
    order: int
    kind: str = 'direct'

    @property
    def scope(self) -> tuple[str, ...] | None:
        if self.kind != 'direct':
            return None
        values = (self.host, self.client, self.tool, self.project, self.cwd)
        if not all(isinstance(value, str) and value and value != 'unknown' for value in values):
            return None
        if not all(
            PurePosixPath(str(path)).is_absolute() and '..' not in PurePosixPath(str(path)).parts
            for path in (self.project, self.cwd)
        ):
            return None
        return (self.host, str(self.client), str(self.tool), str(self.project), str(self.cwd))


def changed_flag(first: str, second: str) -> str | None:
    """Return the changed flag only for a pair of plainly literal commands."""
    if not re.fullmatch(r'[A-Za-z0-9_./:=+%,@ -]+', first) or not re.fullmatch(r'[A-Za-z0-9_./:=+%,@ -]+', second):
        return None
    left, right = first.split(), second.split()
    if len(left) != len(right):
        return None
    differences = [(a, b) for a, b in zip(left, right, strict=True) if a != b]
    if len(differences) != 1:
        return None
    a, b = differences[0]
    if not re.match(r'^--?[A-Za-z0-9]', a) or not re.match(r'^--?[A-Za-z0-9]', b):
        return None
    return b


def candidates(conn: Connection, *, eligible: bool = True, deduplicate: bool = True) -> list[Candidate]:
    query = 'select c.id,c.origin,c.host,c.source,c.native_session,c.native_id,c.evidence from practice_cases c '
    if eligible:
        query += (
            'where (select t.answer from practice_tags t where t.case_id=c.id '
            'order by t.revision desc limit 1) is null '
        )
    rows = conn.execute(query + 'order by c.created_at desc,c.id desc').fetchall()
    tools: dict[tuple[str, str, str, str], set[str]] = {}
    for host, source, session, native_id, name in conn.execute(
        'select s.host,s.source,s.source_session_id,c.source_call_id,c.name '
        'from tool_calls c join turns t on t.id=c.turn_id join sessions s on s.id=t.session_id '
        'join file_versions cf on cf.id=c.file_version_id join file_versions tf on tf.id=t.file_version_id '
        'join file_versions sf on sf.id=s.file_version_id '
        'where c.source=s.source and t.source=s.source and cf.host=s.host and tf.host=s.host and sf.host=s.host '
        'and cf.source=s.source and tf.source=s.source and sf.source=s.source'
    ):
        tools.setdefault((host, source, session, native_id), set()).add(name)
    linked: set[tuple[str, str]] = set()
    cache: dict[str, tuple[list[Any], list[Any]]] = {}
    denied_ids = {
        row[0] for row in conn.execute("select case_id from practice_case_outcomes where evidence->>'state'='denied'")
    }
    reports: dict[str, dict[str, Any]] = {}
    for case_id, origin, host, source, session, native_id, evidence in rows:
        if origin == 'archive':
            report = practice_cases.linked_report(conn, host, source, session, native_id, evidence, cache)
            if report:
                linked.add((host, report['request_id']))
                reports[case_id] = report
    candidates: list[Candidate] = []
    seen: set[tuple[object, ...]] = set()
    for order, (case_id, origin, host, source, session, native_id, evidence) in enumerate(rows):
        if deduplicate and origin == 'observation' and (host, native_id) in linked:
            continue
        kind = practice_archive.kind(origin, evidence, source)
        if kind is None:
            continue
        request = evidence.get('input', {}) if origin == 'archive' else evidence
        report = reports.get(case_id, {})
        project = report.get('project') or request.get('project')
        names = tools.get((host, source, session, native_id), set())
        tool = request.get('tool') if origin == 'observation' else next(iter(names)) if len(names) == 1 else None
        command = request.get('wrapper' if kind == 'wrapper' else 'command')
        if not isinstance(command, str):
            continue
        decision = report.get('reported_decision')
        outcome = evidence.get('outcome', {})
        denied = (
            (isinstance(decision, dict) and decision.get('decision') in ('deny', 'denied'))
            or (isinstance(outcome, dict) and outcome.get('state') == 'denied')
            or case_id in denied_ids
        )
        client = source if origin == 'archive' else ('codex' if request.get('codex_version') else None)
        candidate = Candidate(case_id, host, client, tool, project, request.get('cwd'), command, denied, order, kind)
        key = (*candidate.scope, command) if candidate.scope else None
        if deduplicate and key is not None and key in seen:
            continue
        if key is not None:
            seen.add(key)
        candidates.append(candidate)
    return candidates


def select(conn: Connection, limit: int) -> list[str]:
    choices = candidates(conn)
    selected: list[Candidate] = []
    if limit >= 2:
        buckets: dict[tuple[object, ...], list[Candidate]] = {}
        pairs: list[tuple[Candidate, Candidate]] = []
        for candidate in choices:
            if candidate.scope is None or not re.fullmatch(r'[A-Za-z0-9_./:=+%,@ -]+', candidate.command):
                continue
            tokens = candidate.command.split()
            for index, token in enumerate(tokens):
                if not token.startswith('-'):
                    continue
                key = (*candidate.scope, index, *tokens[:index], None, *tokens[index + 1 :])
                previous = buckets.setdefault(key, [])
                for other in previous:
                    if changed_flag(other.command, candidate.command):
                        pairs.append((other, candidate))
                        break
                previous.append(candidate)
        if pairs:
            selected.extend(min(pairs, key=lambda pair: (max(c.order for c in pair), min(c.order for c in pair))))
    remaining = [candidate for candidate in choices if candidate not in selected]
    groups = Counter((candidate.tool, candidate.host) for candidate in selected)
    while remaining and len(selected) < limit - 1:
        kinds = {c.kind for c in selected}
        hosts = {c.host for c in selected}
        candidate = min(
            remaining,
            key=lambda c: (
                c.kind in kinds,
                limit >= 5 and c.host in hosts,
                groups[c.tool, c.host],
                not c.denied,
                c.order,
            ),
        )
        selected.append(candidate)
        groups[candidate.tool, candidate.host] += 1
        remaining.remove(candidate)
    if remaining and len(selected) < limit:
        selected.append(random.choice(remaining))
    return [candidate.id for candidate in selected]


def recent(conn: Connection, limit: int) -> list[str]:
    selected = []
    with conn.transaction(), conn.cursor(name='recent_practice') as rows:
        rows.itersize = 64
        rows.execute("""
            select c.id,c.origin,c.evidence,c.source from practice_cases c
            where (select t.answer from practice_tags t where t.case_id=c.id
                   order by t.revision desc limit 1) is null
            order by c.created_at desc, c.id
        """)
        for ident, origin, evidence, source in rows:
            if practice_archive.kind(origin, evidence, source):
                selected.append(ident)
                if len(selected) == limit:
                    break
    return selected
