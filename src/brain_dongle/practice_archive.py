"""Classify stored requests without executing them. Rebuild and check pinned inputs."""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import class_row

from brain_dongle.parsers import claude, codex, pi
from brain_dongle.practice_scope import consistent, same_client

PARSERS = {'claude': claude.practice_action, 'codex': codex.practice_action, 'pi': pi.practice_action}
TOOLS = {'claude': {'Bash'}, 'codex': {'exec_command', 'shell_command'}, 'pi': {'bash'}}
WRAPPERS = ('exec', 'functions.exec')
DIRECT = ('Bash', 'bash', 'exec_command', 'shell_command', 'functions.exec_command', 'functions.shell_command')

# Skip quoted text and comments in one pass. This deliberately does not
# resolve aliases, parse regex literals or look inside template strings.
_TOKEN = re.compile(
    r"""//[^\r\n\u2028\u2029]*|/\*.*?(?:\*/|\Z)|"""
    r"""'(?:[^'\\]|\\.)*+'?|"(?:[^"\\]|\\.)*+"?|"""
    r"""`(?:[^`\\]|\\.)*+`?|"""
    r'(?P<shell>(?<![\w$.])tools\s*\.\s*(?:exec_command|shell_command)\s*\()',
    re.DOTALL,
)


def digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True, default=str).encode()).hexdigest()


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def classify(source: str, name: str, value: Any) -> str:
    """Give each linked archive call exactly one coverage category."""
    if isinstance(value, dict) and (
        value.get('tool', name) != name or not consistent(source, value, value.get('workdir'), value.get('cwd'))
    ):
        return 'unresolved'
    if source == 'codex':
        name = name.removeprefix('functions.')
        if name in ('request_user_input', 'request_user_input_async'):
            return 'questions'
        if name == 'exec':
            if (
                not isinstance(value, dict)
                or not _text(value.get('text'))
                or value.keys() & {'command', 'cmd', 'wrapper'}
            ):
                return 'unresolved'
            return 'wrappers' if any(m.lastgroup for m in _TOKEN.finditer(value['text'])) else 'other_wrappers'
    if source == 'claude' and name == 'AskUserQuestion':
        return 'questions'
    if name not in TOOLS.get(source, ()):
        return 'other'
    action = PARSERS[source](name, value)
    if not action or not _text(action[0]) or value.keys() & {'text', 'wrapper'} or {'command', 'cmd'} <= value.keys():
        return 'unresolved'
    if any(value.get(k) is not None and not isinstance(value[k], str) for k in ('description', 'workdir')):
        return 'unresolved'
    return 'direct'


def kind(origin: str, evidence: Any, source: str | None = None) -> str | None:
    """Validate saved shapes before hook links or models. Old direct rows lack a kind."""
    if not isinstance(evidence, dict) or origin not in ('archive', 'observation'):
        return None
    request = evidence.get('input') if origin == 'archive' else evidence
    if not isinstance(request, dict) or request.keys() & {'text', 'cmd', 'input'}:
        return None
    if origin == 'archive' and (evidence.keys() & {'command', 'wrapper'} or 'kind' in request):
        return None
    if any(
        request.get(k) is not None and not isinstance(request[k], str)
        for k in ('cwd', 'description', 'time', 'project', 'branch', 'tool')
    ):
        return None
    tool = request.get('tool')
    label = evidence.get('kind', 'direct')
    if origin == 'archive' and source is not None:
        if source not in TOOLS or not consistent(source, request, request.get('cwd')):
            return None
        if label == 'direct' and tool is not None:
            name = tool.removeprefix('functions.') if source == 'codex' else tool
            if name not in TOOLS[source]:
                return None
    if (
        label == 'direct'
        and 'wrapper' not in request
        and _text(request.get('command'))
        and (tool in DIRECT or ('tool' not in request and 'kind' not in evidence))
    ):
        return 'direct'
    if (
        label == 'wrapper'
        and origin == 'archive'
        and 'command' not in request
        and source in (None, 'codex')
        and tool in WRAPPERS
        and classify('codex', tool, {'text': request.get('wrapper')}) == 'wrappers'
    ):
        return 'wrapper'
    return None


# A growing transcript can produce distinct file versions for one session.
# Check each link, and pin the native identity rather than transient row IDs.
CALLS = """
    select s.host, s.source, s.source_session_id as session, s.cwd, s.git_branch as branch, s.meta,
           t.raw->'client_id' as turn_client, t.seq, t.source_turn_id as turn, c.source_call_id as call, c.name, c.input as args,
           c.ts, c.outcome, c.output, cf.rel_path as path,
           c.source=s.source and t.source=s.source and t.role='assistant'
             and (cf.host, cf.source, cf.rel_path) = (s.host, s.source, sf.rel_path)
             and (tf.host, tf.source, tf.rel_path) = (s.host, s.source, sf.rel_path)
             and (sf.host, sf.source) = (s.host, s.source) as linked,
           p.id as saved_id, p.evidence, p.fingerprint
    from tool_calls c join turns t on t.id=c.turn_id join sessions s on s.id=t.session_id
    join file_versions cf on cf.id=c.file_version_id join file_versions tf on tf.id=t.file_version_id
    join file_versions sf on sf.id=s.file_version_id
    left join practice_cases p on p.origin='archive' and p.host=s.host and p.source=s.source
         and p.native_session=s.source_session_id and p.native_id=c.source_call_id
"""


@dataclass(frozen=True)
class Call:
    host: str
    source: str
    session: str
    cwd: str | None
    branch: str | None
    meta: Any
    turn_client: Any
    seq: int
    turn: str
    call: str
    name: str
    args: Any
    ts: datetime | None
    outcome: str
    output: str | None
    path: str
    linked: bool
    saved_id: str | None
    evidence: Any
    fingerprint: str | None

    @property
    def id(self) -> str:
        return digest(['archive', self.host, self.source, self.session, self.call])

    def category(self) -> str:
        if not self.linked or not all(map(_text, (self.host, self.session, self.turn, self.call, self.path))):
            return 'unresolved'
        category = classify(self.source, self.name, self.args)
        if category in ('direct', 'wrappers'):
            meta = self.meta if self.meta is not None else {}
            if not isinstance(meta, dict) or not consistent(self.source, meta, self.cwd, self.args.get('workdir')):
                return 'unresolved'
            if not same_client(meta.get('client_id'), self.turn_client, self.args.get('client_id')):
                return 'unresolved'
            if not consistent(self.source, self.args, self.cwd) or self.args.get('host', self.host) != self.host:
                return 'unresolved'
            if meta.get('project') and self.args.get('project', meta['project']) != meta['project']:
                return 'unresolved'
        return category

    def snapshot(self, category: str) -> dict[str, Any]:
        request = {'time': self.ts.isoformat() if self.ts else None, 'tool': self.name}
        if self.meta and self.meta.get('project'):
            request['project'] = self.meta['project']
        if self.branch:
            request['branch'] = self.branch
        if category == 'wrappers':
            request['wrapper'] = self.args['text']
        else:
            action = PARSERS[self.source](self.name.removeprefix('functions.'), self.args)
            assert action
            command, description, cwd = action
            request.update(command=command, description=description, cwd=cwd)
        scope = {'session_cwd': self.cwd, 'branch': self.branch or 'unknown'}
        if self.meta and self.meta.get('client_id'):
            scope['client_id'] = self.meta['client_id']
        return {
            'kind': 'wrapper' if category == 'wrappers' else 'direct',
            'input': request,
            'scope': scope,
            'provenance': {'turn': self.turn, 'path': self.path, 'arguments_hash': digest(self.args)},
        }

    def matches(self, snapshot: dict[str, Any]) -> bool:
        if self.saved_id != self.id or kind('archive', self.evidence, self.source) != snapshot['kind']:
            return False
        if 'kind' not in self.evidence:
            # The old fingerprint covered these four fields and the native turn.
            request = {k: snapshot['input'][k] for k in ('command', 'description', 'cwd', 'time')}
            return (
                'client_id' not in snapshot['scope']
                and self.evidence['input'] == request
                and self.evidence.get('provenance') == {'turn': self.turn}
                and self.evidence.get('scope') == {'session_cwd': self.cwd, 'branch': 'unknown'}
                and self.fingerprint == digest({'input': request, 'turn': self.turn})
            )
        return self.fingerprint == digest(snapshot) and all(self.evidence.get(k) == v for k, v in snapshot.items())


def current(conn: psycopg.Connection, case_id: str) -> str:
    """Check that this exact private input still belongs to the same archive call."""
    with conn.cursor(row_factory=class_row(Call)) as cursor:
        row = cursor.execute(CALLS + ' where p.id=%s and c.source=p.source', (case_id,)).fetchone()
    if row is None:
        origin = conn.execute('select origin from practice_cases where id=%s', (case_id,)).fetchone()
        return 'observation' if origin == ('observation',) else 'missing'
    category = row.category()
    if not row.linked:
        return 'conflict'
    if category not in ('direct', 'wrappers') or not row.matches(row.snapshot(category)):
        return 'conflict'
    return 'direct' if category == 'direct' else 'wrapper'


def predictable(conn: psycopg.Connection, ident: str, origin: str, evidence: Any, source: str) -> bool:
    if kind(origin, evidence, source) != 'direct':
        return False
    if origin != 'archive':
        return True
    status = current(conn, ident)
    if status != 'missing' or 'kind' in evidence:
        return status == 'direct'
    # A standalone legacy example has neither a collector ID nor a native
    # call. Never let a broken or deleted archive link become an example.
    row = conn.execute(
        """select host,source,native_session,native_id from practice_cases p
           where p.id=%s and not exists (
             select 1 from tool_calls c where c.source=p.source and c.source_call_id=p.native_id
           )""",
        (ident,),
    ).fetchone()
    return row is not None and ident != digest(['archive', *row])
