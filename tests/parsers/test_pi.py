import shutil
from datetime import UTC, datetime
from pathlib import Path

import psycopg
import pytest
from tests.conftest import CliEnv
from tests.test_land import count, ingest

from brain_dongle.parsers import pi
from brain_dongle.records import ParseContext, Record, Session, ToolCall, Turn

FIXTURES = Path(__file__).parent.parent / 'fixtures' / 'pi'
DEMO = '--tmp-demo--/2026-11-30T10-00-00-000Z_demo-session-0001.jsonl'
OTHER = '--tmp-other--/2026-11-30T10-00-20-000Z_demo-session-0002.jsonl'
SID = 'demo-session-0001'


def run(rel: str) -> list[Record]:
    ctx = ParseContext(host='hostA', source='pi', rel_path=rel, file_version_id=1)
    return list(pi.parse(FIXTURES / rel, ctx))


def turns(rel: str) -> list[Turn]:
    return [r for r in run(rel) if isinstance(r, Turn)]


def calls(rel: str) -> dict[str, ToolCall]:
    return {r.source_call_id: r for r in run(rel) if isinstance(r, ToolCall)}


def test_accepts_only_jsonl() -> None:
    assert pi.accepts(DEMO)
    assert not pi.accepts('--tmp-demo--/notes.txt')


def test_session_fields() -> None:
    (session,) = [r for r in run(DEMO) if isinstance(r, Session)]
    assert session.source_session_id == SID
    assert session.cwd == '/tmp/demo'
    assert session.started_at == datetime(2026, 11, 30, 10, 0, 0, tzinfo=UTC)
    assert session.meta == {'version': 3}
    assert session.model == 'anthropic/claude-demo-1'


def test_turn_count_ids_and_parents() -> None:
    ts = turns(DEMO)
    assert [t.role for t in ts] == ['user'] + ['assistant'] * 5
    assert [t.seq for t in ts] == list(range(6))
    assert [t.source_turn_id for t in ts] == [f'{SID}:{e}' for e in ('u0000001', *(f'a000000{i}' for i in range(1, 6)))]
    # the first message's parent chain ends in non-turn entries only
    assert ts[0].parent_source_turn_id is None
    # parents skip toolResult entries
    assert [t.parent_source_turn_id for t in ts[1:]] == [
        f'{SID}:{e}' for e in ('u0000001', 'a0000001', 'a0000002', 'a0000003', 'a0000004')
    ]
    assert [t.line for t in ts] == [4, 5, 7, 9, 10, 11]
    assert ts[0].ts == datetime(2026, 11, 30, 10, 0, 1, tzinfo=UTC)


def test_text_models_and_raw() -> None:
    ts = turns(DEMO)
    assert ts[0].text == 'List the files here.'
    assert ts[0].model is None
    assert ts[1].text == 'Let me look.'  # thinking skipped
    assert ts[1].model == 'anthropic/claude-demo-1'  # newest model_change
    assert ts[2].model == 'openai/gpt-demo-2'  # the message's own model wins
    assert ts[3].model == 'anthropic/claude-demo-1'
    assert ts[4].text == 'Two files: a.txt and b.txt.'


def test_error_reply_is_a_turn_with_empty_text() -> None:
    err = turns(DEMO)[3]
    assert err.text == ''
    assert not err.interrupted
    assert err.raw['message']['errorMessage'] == 'demo upstream failure'


def test_tool_calls_matched() -> None:
    cs = calls(DEMO)
    ok = cs[f'{SID}:call_demo_1']
    assert (ok.name, ok.input, ok.output, ok.is_error, ok.outcome) == (
        'bash',
        {'command': 'ls'},
        'a.txt\nb.txt',
        False,
        'ok',
    )
    assert ok.source_turn_id == f'{SID}:a0000001'
    assert ok.line == 5
    assert ok.ts == datetime(2026, 11, 30, 10, 0, 2, tzinfo=UTC)
    bad = cs[f'{SID}:call_demo_2']
    assert (bad.output, bad.is_error, bad.outcome) == ('no such file', True, 'error')
    assert all(c.outcome != 'denied' for c in cs.values())


def test_aborted_reply_and_unanswered_call_interrupted() -> None:
    ts = turns(DEMO)
    assert [t.interrupted for t in ts] == [False, False, False, False, False, True]
    unanswered = calls(DEMO)[f'{SID}:call_demo_3']
    assert unanswered.outcome == 'interrupted'
    assert unanswered.output is None


def test_other_file_unanswered_call_unknown_and_ids_scoped() -> None:
    (session,) = [r for r in run(OTHER) if isinstance(r, Session)]
    assert session.model == 'openai/gpt-demo-2'
    (turn,) = turns(OTHER)
    assert turn.source_turn_id == 'demo-session-0002:a0000001'
    assert turn.source_turn_id != f'{SID}:a0000001'
    assert turn.parent_source_turn_id is None
    (c,) = calls(OTHER).values()
    assert c.source_call_id == 'demo-session-0002:call_demo_1'
    assert c.outcome == 'unknown'


def counts(db: psycopg.Connection) -> list[int]:
    return [count(db, t) for t in ('sessions', 'turns', 'tool_calls')]


def test_ingest_then_reparse_same_counts(db: psycopg.Connection, cli_env: CliEnv) -> None:
    shutil.copytree(FIXTURES, cli_env.inbox / 'hostA' / 'pi')
    assert ingest(cli_env) == 0
    first = counts(db)
    assert first == [2, 7, 4]
    assert db.execute('select count(*) from file_versions where parse_error is not null').fetchone() == (0,)
    assert ingest(cli_env, '--reparse', '--source', 'pi') == 0
    assert counts(db) == first
    rows = db.execute('select kind, count(*) from corrections where source = %s group by 1 order by 1', ('pi',))
    assert rows.fetchall() == [('interrupted_call', 1), ('interrupted_turn', 1)]


@pytest.mark.parametrize('rel', [DEMO, OTHER])
def test_every_record_carries_a_line(rel: str) -> None:
    assert all(r.line is not None for r in run(rel) if isinstance(r, Turn | ToolCall))


def _write(tmp_path: Path, lines: list[str], trailing_newline: bool = True) -> Path:
    path = tmp_path / 's.jsonl'
    path.write_text('\n'.join(lines) + ('\n' if trailing_newline else ''))
    return path


def _parse(path: Path) -> list[Record]:
    return list(pi.parse(path, ParseContext(host='h', source='pi', rel_path='x/s.jsonl', file_version_id=1)))


SESSION = '{"type":"session","id":"s1","timestamp":"2026-11-30T10:00:00.000Z","cwd":"/x"}'


def _asst(entry_id: str, parent: str | None, provider: str, model: str, content: str = '[]') -> str:
    return (
        f'{{"type":"message","id":"{entry_id}","parentId":{"null" if parent is None else chr(34) + parent + chr(34)},'
        f'"timestamp":"2026-11-30T10:00:01.000Z","message":{{"role":"assistant","content":{content},'
        f'"stopReason":"stop","provider":"{provider}","model":"{model}"}}}}'
    )


def test_torn_last_line_is_skipped(tmp_path: Path) -> None:
    path = _write(tmp_path, [SESSION, _asst('a1', None, 'p', 'm1'), '{"type":"mess'], trailing_newline=False)
    records = _parse(path)
    assert [type(r) for r in records] == [Session, Turn]


def test_bad_line_in_the_middle_raises_with_the_line(tmp_path: Path) -> None:
    path = _write(tmp_path, [SESSION, '{not json', _asst('a1', None, 'p', 'm1')])
    with pytest.raises(ValueError, match=r'^line 2: '):
        _parse(path)


def test_session_model_is_the_first_assistant_turns(tmp_path: Path) -> None:
    path = _write(tmp_path, [SESSION, _asst('a1', None, 'p', 'first'), _asst('a2', 'a1', 'q', 'last')])
    (session,) = [r for r in _parse(path) if isinstance(r, Session)]
    assert session.model == 'p/first'


def test_tool_result_operation_aborted_is_interrupted(tmp_path: Path) -> None:
    calls_json = (
        '[{"type":"toolCall","id":"c1","name":"bash","arguments":{}},'
        '{"type":"toolCall","id":"c2","name":"bash","arguments":{}}]'
    )

    def result(entry_id: str, parent: str, call_id: str, text: str) -> str:
        return (
            f'{{"type":"message","id":"{entry_id}","parentId":"{parent}","timestamp":"2026-11-30T10:00:02.000Z",'
            f'"message":{{"role":"toolResult","toolCallId":"{call_id}","toolName":"bash",'
            f'"content":[{{"type":"text","text":"{text}"}}],"isError":true}}}}'
        )

    path = _write(
        tmp_path,
        [
            SESSION,
            _asst('a1', None, 'p', 'm', calls_json),
            result('r1', 'a1', 'c1', 'Operation aborted'),
            result('r2', 'r1', 'c2', 'Operation aborted by hand'),
        ],
    )
    by_id = {r.source_call_id: r for r in _parse(path) if isinstance(r, ToolCall)}
    assert by_id['s1:c1'].outcome == 'interrupted'
    assert by_id['s1:c1'].is_error is True
    assert by_id['s1:c2'].outcome == 'error'


def _abort_file(tmp_path: Path, is_error: bool) -> Path:
    flag = 'true' if is_error else 'false'
    call = '[{"type":"toolCall","id":"c1","name":"bash","arguments":{}}]'
    result = (
        '{"type":"message","id":"r1","parentId":"a1","timestamp":"2026-11-30T10:00:02.000Z",'
        '"message":{"role":"toolResult","toolCallId":"c1","toolName":"bash",'
        f'"content":[{{"type":"text","text":"Operation aborted"}}],"isError":{flag}}}}}'
    )
    return _write(tmp_path, [SESSION, _asst('a1', None, 'p', 'm', call), result])


def test_tool_abort_marks_the_calling_turn_interrupted(tmp_path: Path) -> None:
    records = _parse(_abort_file(tmp_path, is_error=True))
    (call,) = [r for r in records if isinstance(r, ToolCall)]
    (turn,) = [r for r in records if isinstance(r, Turn)]
    assert call.outcome == 'interrupted'
    assert turn.interrupted is True


def test_same_text_without_is_error_leaves_call_and_turn_alone(tmp_path: Path) -> None:
    records = _parse(_abort_file(tmp_path, is_error=False))
    (call,) = [r for r in records if isinstance(r, ToolCall)]
    (turn,) = [r for r in records if isinstance(r, Turn)]
    assert call.outcome == 'ok'
    assert turn.interrupted is False


def test_tool_abort_ingests_both_corrections(tmp_path: Path, db: psycopg.Connection, cli_env: CliEnv) -> None:
    target = cli_env.inbox / 'hostA' / 'pi' / 'proj' / 's.jsonl'
    target.parent.mkdir(parents=True)
    shutil.copy(_abort_file(tmp_path, is_error=True), target)
    assert ingest(cli_env) == 0
    rows = db.execute('select kind, count(*) from corrections where source = %s group by 1 order by 1', ('pi',))
    assert rows.fetchall() == [('interrupted_call', 1), ('interrupted_turn', 1)]


def test_tool_abort_turn_marks_a_no_result_sibling_call_interrupted(tmp_path: Path) -> None:
    calls_json = (
        '[{"type":"toolCall","id":"c1","name":"bash","arguments":{}},'
        '{"type":"toolCall","id":"c2","name":"bash","arguments":{}}]'
    )
    result = (
        '{"type":"message","id":"r1","parentId":"a1","timestamp":"2026-11-30T10:00:02.000Z",'
        '"message":{"role":"toolResult","toolCallId":"c1","toolName":"bash",'
        '"content":[{"type":"text","text":"Operation aborted"}],"isError":true}}'
    )
    records = _parse(_write(tmp_path, [SESSION, _asst('a1', None, 'p', 'm', calls_json), result]))
    by_id = {r.source_call_id: r for r in records if isinstance(r, ToolCall)}
    (turn,) = [r for r in records if isinstance(r, Turn)]
    assert by_id['s1:c1'].outcome == 'interrupted'
    assert by_id['s1:c2'].outcome == 'interrupted'
    assert turn.interrupted is True
