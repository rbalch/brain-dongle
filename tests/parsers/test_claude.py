import json
import shutil
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from tests.conftest import CliEnv
from tests.test_land import count, ingest

from brain_dongle.parsers import claude
from brain_dongle.records import ParseContext, Record, Session, ToolCall, Turn

FIXTURES = Path(__file__).parent.parent / 'fixtures' / 'claude'
MAIN_REL = '-tmp-demo/demo-session-1.jsonl'
SUB_REL = '-tmp-demo/demo-session-1/subagents/agent-a1b2c3.jsonl'
SID = 'demo-session-1'
SUB_SID = 'demo-session-1/agent-a1b2c3'

# Fixture turn records: user u1 and u2 (2) plus assistant a0..a8 (9); the tool_result-only user records r2..r6 are not turns.
MAIN_TURNS = 11
# Subagent file: user su1 plus assistant sa1 and sa2; sr1 is tool_result-only.
SUB_TURNS = 3
MAIN_CALLS = 6


def ctx(rel: str) -> ParseContext:
    return ParseContext(host='hostA', source='claude', rel_path=rel, file_version_id=1)


def run(rel: str) -> list[Record]:
    return list(claude.parse(FIXTURES / rel, ctx(rel)))


def sessions(records: list[Record]) -> dict[str, Session]:
    return {r.source_session_id: r for r in records if isinstance(r, Session)}


def turns(records: list[Record], sid: str) -> list[Turn]:
    return [r for r in records if isinstance(r, Turn) and r.source_session_id == sid]


def calls(records: list[Record]) -> dict[str, ToolCall]:
    return {r.source_call_id: r for r in records if isinstance(r, ToolCall)}


@pytest.fixture(scope='module')
def parsed() -> list[Record]:
    return run(MAIN_REL) + run(SUB_REL)


def test_sessions_and_counts(parsed: list[Record]) -> None:
    found = sessions(parsed)
    assert set(found) == {SID, SUB_SID}
    assert found[SUB_SID].parent_source_session_id == SID
    assert found[SID].parent_source_session_id is None
    assert len(turns(parsed, SID)) == MAIN_TURNS
    assert len(turns(parsed, SUB_SID)) == SUB_TURNS
    all_calls = [r for r in parsed if isinstance(r, ToolCall)]
    main_turn_ids = {t.source_turn_id for t in turns(parsed, SID)}
    assert len([c for c in all_calls if c.source_turn_id in main_turn_ids]) == MAIN_CALLS


def test_session_fields(parsed: list[Record]) -> None:
    main = sessions(parsed)[SID]
    assert main.cwd == '/tmp/demo'
    assert main.git_branch == 'main'
    assert main.model == 'claude-demo-1'  # the first assistant record is <synthetic>
    assert main.title == 'Last title'
    # the mode line (08:00) and the last ai-title (10:00) lie outside the turns
    assert main.started_at == datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
    assert main.ended_at == datetime(2026, 12, 1, 9, 0, 15, tzinfo=UTC)
    assert main.meta is not None
    assert main.meta['skipped_lines'] == 1
    assert (sessions(parsed)[SUB_SID].meta or {}).get('skipped_lines', 0) == 0


def test_subagent_records_belong_to_the_subagent(parsed: list[Record]) -> None:
    sub_turns = turns(parsed, SUB_SID)
    assert {t.source_turn_id for t in sub_turns} == {'su1', 'sa1', 'sa2'}
    assert calls(parsed)['toolu_sub'].source_turn_id == 'sa1'
    assert not [t for t in turns(parsed, SID) if t.source_turn_id.startswith('s')]


def test_turn_shape(parsed: list[Record]) -> None:
    by_id = {t.source_turn_id: t for t in turns(parsed, SID)}
    assert by_id['u1'].role == 'user'
    assert by_id['u1'].text == 'list the files, then clean up tmp'
    assert by_id['a1'].text in ('', None)  # thinking only
    assert by_id['a8'].text == 'Listed the files; nothing else was safe to do.'
    assert by_id['a2'].parent_source_turn_id == 'a1'
    assert [t.seq for t in turns(parsed, SID)] == sorted(t.seq for t in turns(parsed, SID))
    assert 'r2' not in by_id


def test_call_outcomes(parsed: list[Record]) -> None:
    c = calls(parsed)
    assert (c['toolu_ok'].outcome, c['toolu_ok'].denied_by) == ('ok', None)
    assert c['toolu_ok'].name == 'Bash'
    assert c['toolu_ok'].input == {'command': 'ls'}
    assert c['toolu_ok'].output == 'a.txt\nb.txt'
    assert (c['toolu_rej'].outcome, c['toolu_rej'].denied_by) == ('denied', 'user')
    assert (c['toolu_pol'].outcome, c['toolu_pol'].denied_by) == ('denied', 'policy')
    assert c['toolu_int'].outcome == 'interrupted'
    assert (c['toolu_err'].outcome, c['toolu_err'].is_error) == ('error', True)
    assert c['toolu_err'].output == 'File does not exist.'
    assert c['toolu_none'].outcome == 'unknown'
    assert c['toolu_sub'].outcome == 'ok'


def test_exactly_one_interrupted_turn(parsed: list[Record]) -> None:
    flagged = [t.source_turn_id for t in parsed if isinstance(t, Turn) and t.interrupted]
    assert flagged == ['a8']  # the tool_result carrying the marker (r5) is not a turn


def test_accepts() -> None:
    assert claude.accepts('-tmp-demo/x.jsonl')
    assert claude.accepts('-tmp-demo/s/subagents/agent-a.jsonl')
    assert not claude.accepts('memory/MEMORY.md')
    assert not claude.accepts('-tmp-demo/memory/MEMORY.md')
    assert not claude.accepts('x.json')
    assert not claude.accepts('x.txt')


def write(tmp_path: Path, name: str, data: bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def test_only_junk_raises(tmp_path: Path) -> None:
    path = write(tmp_path, 'junk.jsonl', b'not json\nstill not\n')
    with pytest.raises(ValueError):
        list(claude.parse(path, ctx('p/junk.jsonl')))


def test_invalid_utf8_raises(tmp_path: Path) -> None:
    path = write(tmp_path, 'bad.jsonl', b'{"type":"mode"}\n\xff\xfe\n')
    with pytest.raises(UnicodeDecodeError):
        list(claude.parse(path, ctx('p/bad.jsonl')))


def test_junk_line_among_good_lines_is_skipped(tmp_path: Path) -> None:
    good = (FIXTURES / MAIN_REL).read_bytes()
    path = write(tmp_path, 's.jsonl', b'junk\n' + good)
    records = list(claude.parse(path, ctx('p/s.jsonl')))
    meta = sessions(records)[SID].meta
    assert meta is not None
    assert meta['skipped_lines'] == 2


def test_odd_tool_use_result_types_are_guarded(tmp_path: Path) -> None:
    ask = {
        'type': 'assistant',
        'uuid': 'a',
        'sessionId': 's',
        'timestamp': '2026-12-01T09:00:00Z',
        'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 't1', 'name': 'X', 'input': {}}]},
    }
    for odd in (None, 'text', [1, 2], 7):
        answer = {
            'type': 'user',
            'uuid': 'r',
            'parentUuid': 'a',
            'sessionId': 's',
            'timestamp': '2026-12-01T09:00:01Z',
            'toolUseResult': odd,
            'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'x'}]},
        }
        text = '\n'.join(json.dumps(r) for r in (ask, answer)) + '\n'
        records = list(claude.parse(write(tmp_path, 's.jsonl', text.encode()), ctx('p/s.jsonl')))
        assert calls(records)['t1'].outcome == 'ok'


def load_fixture(env: CliEnv) -> None:
    shutil.copytree(FIXTURES, env.inbox / 'hostA' / 'claude')


def test_ingest_and_reparse_give_identical_counts(db: psycopg.Connection, cli_env: CliEnv) -> None:
    load_fixture(cli_env)
    assert ingest(cli_env) == 0
    assert db.execute('select status, parse_errors from ingest_runs').fetchone() == ('ok', 0)

    def snapshot() -> list[int]:
        return [count(db, t) for t in ('sessions', 'turns', 'tool_calls', 'corrections')]

    first = snapshot()
    assert first == [2, MAIN_TURNS + SUB_TURNS, MAIN_CALLS + 1, 4]
    kinds = db.execute('select kind, count(*) from corrections group by 1 order by 1').fetchall()
    assert kinds == [('denied_call', 2), ('interrupted_call', 1), ('interrupted_turn', 1)]
    assert ingest(cli_env, '--reparse', '--source', 'claude') == 0
    assert snapshot() == first
    parent = db.execute(
        'select p.source_session_id from sessions c join sessions p on p.id = c.parent_session_id '
        "where c.source_session_id = 'demo-session-1/agent-a1b2c3'"
    ).fetchone()
    assert parent == (SID,)


def record(kind: str, uuid: str, stamp: str, content: object, **extra: object) -> dict[str, object]:
    return {
        'type': kind,
        'uuid': uuid,
        'sessionId': 's',
        'timestamp': stamp,
        'message': {'role': kind, 'content': content},
        **extra,
    }


def parse_lines(tmp_path: Path, items: list[dict[str, object]], rel: str = 'p/s.jsonl') -> list[Record]:
    text = '\n'.join(json.dumps(i) for i in items) + '\n'
    return list(claude.parse(write(tmp_path, 's.jsonl', text.encode()), ctx(rel)))


def tool_use(uuid: str, stamp: str) -> dict[str, object]:
    return record('assistant', uuid, stamp, [{'type': 'tool_use', 'id': 't1', 'name': 'X', 'input': {}}])


def tool_result(uuid: str, stamp: str, **extra: object) -> dict[str, object]:
    return record('user', uuid, stamp, [{'type': 'tool_result', 'tool_use_id': 't1', 'content': 'x'}], **extra)


def test_tool_result_only_records_stay_out_of_started_and_ended(tmp_path: Path) -> None:
    items = [
        tool_result('early', '2026-12-01T07:00:00Z'),
        record('user', 'u', '2026-12-01T09:00:00Z', 'hi'),
        tool_use('a', '2026-12-01T09:00:01Z'),
        tool_result('late', '2026-12-01T11:00:00Z'),
    ]
    session = sessions(parse_lines(tmp_path, items))['s']
    assert session.started_at == datetime(2026, 12, 1, 9, 0, 0, tzinfo=UTC)
    assert session.ended_at == datetime(2026, 12, 1, 9, 0, 1, tzinfo=UTC)


def test_denied_beats_interrupted(tmp_path: Path) -> None:
    items = [
        tool_use('a', '2026-12-01T09:00:01Z'),
        tool_result(
            'r',
            '2026-12-01T09:00:02Z',
            permissionDecision={'decision': 'reject', 'source': 'user_reject'},
            toolUseResult={'interrupted': True},
        ),
    ]
    call = calls(parse_lines(tmp_path, items))['t1']
    assert (call.outcome, call.denied_by) == ('denied', 'user')


def test_workflow_subagent_never_touches_the_parent(tmp_path: Path) -> None:
    rel = '-tmp-demo/demo-session-1/subagents/workflows/wf1/agent-w1.jsonl'
    assert claude.accepts(rel)
    source = (FIXTURES / SUB_REL).read_bytes()
    records = list(claude.parse(write(tmp_path, 'w.jsonl', source), ctx(rel)))
    found = sessions(records)
    assert set(found) == {'demo-session-1/agent-w1'}
    assert found['demo-session-1/agent-w1'].parent_source_session_id == SID
    assert {r.source_session_id for r in records if isinstance(r, Turn)} == {'demo-session-1/agent-w1'}


def test_other_paths_are_landed_but_not_parsed(tmp_path: Path) -> None:
    for rel in ('-tmp-demo/demo-session-1/journal.jsonl', '-tmp-demo/s/subagents/notes.jsonl', 'x.jsonl'):
        assert not claude.accepts(rel)
        with pytest.raises(ValueError):
            list(claude.parse(write(tmp_path, 'j.jsonl', (FIXTURES / MAIN_REL).read_bytes()), ctx(rel)))


def test_workflow_file_in_ingest_leaves_parent_counts(db: psycopg.Connection, cli_env: CliEnv) -> None:
    load_fixture(cli_env)
    target = cli_env.inbox / 'hostA/claude' / '-tmp-demo/demo-session-1/subagents/workflows/wf1/agent-w1.jsonl'
    target.parent.mkdir(parents=True)
    target.write_bytes((FIXTURES / SUB_REL).read_bytes().replace(b'"su1"', b'"wu1"').replace(b'"sa', b'"wa'))
    assert ingest(cli_env) == 0
    row = db.execute(
        'select title, (select count(*) from turns t where t.session_id = s.id) from sessions s '
        "where source_session_id = 'demo-session-1'"
    ).fetchone()
    assert row == ('Last title', MAIN_TURNS)
    assert count(db, 'sessions') == 3
