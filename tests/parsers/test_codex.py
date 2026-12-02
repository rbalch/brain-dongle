import json
import shutil
from pathlib import Path

import psycopg
from tests.conftest import CliEnv
from tests.test_land import count, ingest

from brain_dongle.parsers import codex
from brain_dongle.records import ParseContext, Session, ToolCall, Turn

FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures' / 'codex'
OLD = '2025/08/10/rollout-2025-08-10T09-00-00-11111111-aaaa-4000-8000-000000000001.jsonl'
NEW = '2026/11/20/rollout-2026-11-20T10-00-00-22222222-bbbb-4000-8000-000000000002.jsonl'
OLD_ID = '11111111-aaaa-4000-8000-000000000001'
NEW_ID = '22222222-bbbb-4000-8000-000000000002'


def run(path: Path, rel: str | None = None) -> tuple[Session, dict[str, Turn], dict[str, ToolCall]]:
    ctx = ParseContext(host='hostA', source='codex', rel_path=rel or path.name, file_version_id=1)
    records = list(codex.parse(path, ctx))
    sessions = [r for r in records if isinstance(r, Session)]
    assert len(sessions) == 1
    turns = {r.source_turn_id: r for r in records if isinstance(r, Turn)}
    calls = {r.source_call_id: r for r in records if isinstance(r, ToolCall)}
    return sessions[0], turns, calls


def jsonl(tmp_path: Path, lines: list[dict[str, object]], name: str = 'rollout-x.jsonl') -> Path:
    path = tmp_path / name
    path.write_text(''.join(json.dumps(x) + '\n' for x in lines))
    return path


def test_accepts() -> None:
    assert codex.accepts(OLD)
    assert not codex.accepts('2026/11/20/notes.txt')


def test_new_style_session() -> None:
    session, turns, _ = run(FIXTURES / NEW)
    assert session.source_session_id == NEW_ID
    assert session.cwd == '/work/proj'
    assert session.git_branch == 'feat/x'
    assert session.model == 'gpt-test'
    assert session.meta is not None
    assert session.meta['cli_version'] == '0.120.0'
    assert session.meta['model_provider'] == 'openai'
    assert session.meta['git']['commit_hash'] == 'def456'
    assert session.started_at is not None and session.ended_at is not None
    assert session.started_at < session.ended_at
    assert len(turns) == 8


def test_old_header_session() -> None:
    session, turns, _ = run(FIXTURES / OLD)
    assert session.source_session_id == OLD_ID
    assert session.cwd is None
    assert session.git_branch == 'main'
    assert session.started_at == session.ended_at
    assert session.started_at is not None
    assert len(turns) == 8


def test_injected_user_text_skipped() -> None:
    for rel, first_ask in ((OLD, 'list the files'), (NEW, 'check the repo')):
        _, turns, _ = run(FIXTURES / rel)
        assert not any('environment_context' in (t.text or '') for t in turns.values())
        assert next(t.text for t in turns.values() if t.role == 'user') == first_ask


def test_turn_ids_and_seq() -> None:
    _, turns, _ = run(FIXTURES / NEW)
    assert list(turns) == [f'{NEW_ID}:{n}' for n in (5, 6, 10, 11, 12, 15, 16, 17)]
    assert [t.seq for t in turns.values()] == list(range(8))
    assert [t.role for t in turns.values()] == [
        'user',
        'assistant',
        'assistant',
        'user',
        'assistant',
        'assistant',
        'user',
        'assistant',
    ]
    assert turns[f'{NEW_ID}:6'].text in (None, '')
    assert turns[f'{NEW_ID}:10'].text == 'checked'


def test_calls_matched_to_outputs() -> None:
    _, _, calls = run(FIXTURES / NEW)
    c1, c2, c3, c4 = (calls[f'new-call-{i}'] for i in range(1, 5))
    assert c1.source_turn_id == f'{NEW_ID}:6'
    assert c2.source_turn_id == f'{NEW_ID}:6'
    assert (c1.outcome, c1.is_error) == ('ok', False)
    assert c1.input == {'command': ['ls', '-la']}
    assert c1.name == 'shell'
    assert c2.name == 'apply_patch'
    assert c2.input == {'text': '*** Begin Patch\n*** End Patch'}
    assert c2.output == 'Done'
    assert c2.outcome == 'unknown'
    assert (c3.outcome, c3.is_error) == ('error', True)
    assert c3.output is not None and 'lint errors' in c3.output
    assert c4.output is None


def test_second_ask_call_not_attached_to_first_answer() -> None:
    for rel, sid, first_answer, second in ((OLD, OLD_ID, 6, 8), (NEW, NEW_ID, 10, 12)):
        _, turns, calls = run(FIXTURES / rel)
        later = [c for c in calls.values() if c.source_turn_id == f'{sid}:{second}']
        assert len(later) == 1
        assert not any(c.source_turn_id == f'{sid}:{first_answer}' for c in calls.values())
        assert turns[f'{sid}:{second}'].role == 'assistant'


def test_abort_after_user_message_makes_synthetic_interrupted_turn() -> None:
    _, turns, calls = run(FIXTURES / OLD)
    synthetic = turns[f'{OLD_ID}:13']
    assert (synthetic.role, synthetic.text, synthetic.interrupted) == ('assistant', '', True)
    assert [t.interrupted for t in turns.values()].count(True) == 1
    assert all(c.outcome != 'interrupted' for c in calls.values())


def test_unanswered_call_is_interrupted() -> None:
    _, turns, calls = run(FIXTURES / NEW)
    assert calls['new-call-4'].outcome == 'interrupted'
    assert calls['new-call-4'].source_turn_id == f'{NEW_ID}:17'
    assert turns[f'{NEW_ID}:17'].interrupted
    assert [t.interrupted for t in turns.values()].count(True) == 1


def test_unknown_types_skipped() -> None:
    # fixtures carry an unknown line type (old) and an unknown payload type (new); both parse cleanly
    run(FIXTURES / OLD)
    run(FIXTURES / NEW)


def test_no_header_uses_filename_stem(tmp_path: Path) -> None:
    path = jsonl(
        tmp_path,
        [{'timestamp': '2026-01-01T00:00:00Z', 'type': 'event_msg', 'payload': {'type': 'task_started'}}],
        'rollout-abc.jsonl',
    )
    session, turns, _ = run(path)
    assert session.source_session_id == 'rollout-abc'
    assert not turns


def test_denied_by_user_and_policy(tmp_path: Path) -> None:
    def call(i: int, cid: str) -> dict[str, object]:
        p = {'type': 'function_call', 'name': 'shell', 'arguments': '{}', 'call_id': cid}
        return {'timestamp': f'2026-01-01T00:00:0{i}Z', 'type': 'response_item', 'payload': p}

    def out(i: int, cid: str, text: str) -> dict[str, object]:
        p = {'type': 'function_call_output', 'call_id': cid, 'output': text}
        return {'timestamp': f'2026-01-01T00:00:0{i}Z', 'type': 'response_item', 'payload': p}

    user: dict[str, object] = {
        'timestamp': '2026-01-01T00:00:00Z',
        'type': 'response_item',
        'payload': {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': 'go'}]},
    }
    path = jsonl(
        tmp_path,
        [
            user,
            call(1, 'd1'),
            out(2, 'd1', 'exec command rejected by user'),
            call(3, 'd2'),
            out(4, 'd2', 'rejected by configuration'),
        ],
    )
    _, _, calls = run(path)
    assert (calls['d1'].outcome, calls['d1'].denied_by) == ('denied', 'user')
    assert (calls['d2'].outcome, calls['d2'].denied_by) == ('denied', 'policy')


def test_ingest_and_reparse_counts(db: psycopg.Connection, cli_env: CliEnv) -> None:
    dest = cli_env.inbox / 'hostA' / 'codex'
    shutil.copytree(FIXTURES, dest)
    assert ingest(cli_env) == 0
    assert db.execute('select parse_errors from ingest_runs').fetchone() == (0,)
    assert db.execute('select source, count(*) from sessions group by 1').fetchall() == [('codex', 2)]
    kinds = "select kind, count(*) from corrections where source = 'codex' group by 1 order by 1"
    expected = [('interrupted_call', 1), ('interrupted_turn', 2)]
    assert db.execute(kinds).fetchall() == expected
    first = [count(db, t) for t in ('sessions', 'turns', 'tool_calls')]
    assert first == [2, 16, 6]
    assert ingest(cli_env, '--reparse', '--source', 'codex') == 0
    assert [count(db, t) for t in ('sessions', 'turns', 'tool_calls')] == first
    assert db.execute(kinds).fetchall() == expected


def _item(i: int, payload: dict[str, object], kind: str = 'response_item') -> dict[str, object]:
    return {'timestamp': f'2026-01-01T00:00:{i:02d}Z', 'type': kind, 'payload': payload}


def _ask(i: int, text: str = 'go') -> dict[str, object]:
    return _item(i, {'type': 'message', 'role': 'user', 'content': [{'type': 'input_text', 'text': text}]})


def _call(i: int, cid: str) -> dict[str, object]:
    return _item(i, {'type': 'function_call', 'name': 'shell', 'arguments': '{}', 'call_id': cid})


def _out(i: int, cid: str, text: str) -> dict[str, object]:
    return _item(i, {'type': 'function_call_output', 'call_id': cid, 'output': text})


def _declined(i: int, cid: str) -> dict[str, object]:
    return _item(i, {'type': 'patch_apply_end', 'call_id': cid, 'status': 'declined'}, 'event_msg')


def test_declined_patch_with_user_text(tmp_path: Path) -> None:
    path = jsonl(tmp_path, [_ask(0), _call(1, 'p1'), _declined(2, 'p1'), _out(3, 'p1', 'patch rejected by user')])
    _, _, calls = run(path)
    assert (calls['p1'].outcome, calls['p1'].denied_by) == ('denied', 'user')


def test_declined_patch_with_policy_text(tmp_path: Path) -> None:
    path = jsonl(tmp_path, [_ask(0), _call(1, 'p1'), _declined(2, 'p1'), _out(3, 'p1', 'rejected by configuration')])
    _, _, calls = run(path)
    assert (calls['p1'].outcome, calls['p1'].denied_by) == ('denied', 'policy')


def test_declined_with_unknown_text_has_no_denied_by(tmp_path: Path) -> None:
    path = jsonl(tmp_path, [_ask(0), _call(1, 'p1'), _out(2, 'p1', 'timed out'), _declined(3, 'p1')])
    _, _, calls = run(path)
    assert (calls['p1'].outcome, calls['p1'].denied_by) == ('denied', None)


def test_aborted_by_user_output_is_interrupted(tmp_path: Path) -> None:
    path = jsonl(
        tmp_path,
        [
            _ask(0),
            _call(1, 'a1'),
            _out(2, 'a1', 'aborted by user after 3.4s'),
            _call(3, 'a2'),
            _out(4, 'a2', 'Wall time: 1.2 seconds\naborted by user'),
        ],
    )
    _, _, calls = run(path)
    assert calls['a1'].outcome == 'interrupted'
    assert calls['a2'].outcome == 'interrupted'
    assert calls['a1'].output == 'aborted by user after 3.4s'


def test_later_output_does_not_overwrite_interrupted(tmp_path: Path) -> None:
    abort = _item(2, {'type': 'turn_aborted', 'reason': 'interrupted'}, 'event_msg')
    exit0 = json.dumps({'output': 'x', 'metadata': {'exit_code': 0}})
    _, _, calls = run(jsonl(tmp_path, [_ask(0), _call(1, 'a1'), abort, _out(3, 'a1', exit0)]))
    assert calls['a1'].outcome == 'interrupted'


def test_user_shell_command_stays_a_user_turn(tmp_path: Path) -> None:
    text = '<user_shell_command>\n<command>ls</command>\n</user_shell_command>'
    _, turns, _ = run(jsonl(tmp_path, [_ask(0, text)]))
    assert [(t.role, t.text) for t in turns.values()] == [('user', text)]


def test_budget_stop_output_is_not_interrupted(tmp_path: Path) -> None:
    text = 'aborted before handler start: rollout budget exhausted'
    _, _, calls = run(jsonl(tmp_path, [_ask(0), _call(1, 'b1'), _out(2, 'b1', text)]))
    assert calls['b1'].outcome == 'unknown'
    assert calls['b1'].output == text
