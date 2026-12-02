from datetime import UTC, datetime

import psycopg
import pytest

from brain_dongle import cli, store
from brain_dongle.records import ParseContext, Record, Session, ToolCall, Turn
from tests.conftest import CliEnv

ESC = '\x1b'


def at(hms: str, day: str = '2026-12-03') -> datetime:
    return datetime.fromisoformat(f'{day}T{hms}+00:00').astimezone(UTC)


def seed(db: psycopg.Connection, host: str, source: str, records: list[Record], tag: str) -> None:
    db.execute('insert into raw_files (sha256, size, archive_path) values (%s, 1, %s)', (tag, f'/tmp/{tag}'))
    row = db.execute(
        'insert into file_versions (host, source, rel_path, sha256) values (%s, %s, %s, %s) returning id',
        (host, source, f'p/{tag}.jsonl', tag),
    ).fetchone()
    assert row is not None
    store.upsert(db, ParseContext(host=host, source=source, rel_path=f'p/{tag}.jsonl', file_version_id=row[0]), records)


def session(
    db: psycopg.Connection,
    sid: str,
    *,
    host: str = 'hostA',
    source: str = 'claude',
    started: str | None = '10:00:00',
    day: str = '2026-12-03',
    cwd: str | None = None,
    git_branch: str | None = None,
    model: str | None = None,
    title: str | None = None,
    parent: str | None = None,
    extra: list[Record] | None = None,
) -> None:
    rec = Session(
        source_session_id=sid,
        started_at=at(started, day) if started else None,
        cwd=cwd,
        git_branch=git_branch,
        model=model,
        title=title,
        parent_source_session_id=parent,
    )
    seed(db, host, source, [rec, *(extra or [])], tag=f'{source}-{host}-{sid}')


def show(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    capsys.readouterr()
    code = cli.main(['show', *argv])
    return code, capsys.readouterr().out


def firsts(out: str) -> list[str]:
    return [ln.split()[0] for ln in out.strip().splitlines()]


def test_list_newest_first_limit_source(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    session(db, 'aaaaaaaa-1', day='2026-12-01', title='old')
    session(db, 'bbbbbbbb-2', day='2026-12-02', source='codex', title='mid')
    session(db, 'cccccccc-3', day='2026-12-03', title='new')
    code, out = show(capsys)
    assert code == 0
    assert firsts(out) == ['cccccccc', 'bbbbbbbb', 'aaaaaaaa']
    first = out.splitlines()[0]
    assert 'claude hostA 2026-12-03 10:00' in first
    assert first.endswith('new')
    assert firsts(show(capsys, '--limit', '2')[1]) == ['cccccccc', 'bbbbbbbb']
    assert firsts(show(capsys, '--source', 'codex')[1]) == ['bbbbbbbb']


def test_list_counts(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'abcdef12-demo'
    session(
        db,
        sid,
        extra=[
            Turn(source_session_id=sid, source_turn_id='u1', seq=1, role='user', text='hi'),
            Turn(source_session_id=sid, source_turn_id='a1', seq=2, role='assistant', interrupted=True),
        ],
    )
    out = show(capsys)[1]
    assert '2 turns' in out
    assert '1 corrections' in out


def test_show_turns_denied_interrupted(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = 'abcdef12-demo'
    session(
        db,
        sid,
        cwd='/tmp/demo',
        git_branch='main',
        model='m1',
        extra=[
            Turn(
                source_session_id=sid,
                source_turn_id='a1',
                seq=2,
                role='assistant',
                ts=at('10:00:05'),
                text='running ls',
                interrupted=True,
            ),
            Turn(source_session_id=sid, source_turn_id='u1', seq=1, role='user', ts=at('10:00:00'), text='list\nfiles'),
            Turn(source_session_id=sid, source_turn_id='s1', seq=3, role='system', text='sys'),
            ToolCall(
                source_turn_id='a1',
                source_call_id='c1',
                name='Bash',
                input={'command': 'ls'},
                outcome='denied',
                denied_by='user',
            ),
            ToolCall(
                source_turn_id='a1',
                source_call_id='c2',
                name='Read',
                input={'file_path': '/x'},
                outcome='ok',
                output='body',
            ),
        ],
    )
    code, out = show(capsys, 'abcdef12')
    assert code == 0
    lines = out.splitlines()
    assert 'cwd: /tmp/demo' in out and 'branch: main' in out and 'model: m1' in out
    i = lines.index('[10:00:00] user: list⏎files')
    assert lines[i + 1] == '[10:00:05] assistant: running ls INTERRUPTED'
    assert lines[i + 2] == '  → Bash ls [DENIED(user)]'
    assert lines[i + 3] == '  → Read /x [ok]'
    assert lines[i + 4] == '[--:--:--] system: sys'
    assert 'body' not in out
    assert 'body' in show(capsys, 'abcdef12', '--full')[1]


def test_outcome_labels(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'abcdef12-x'
    calls: list[Record] = [
        ToolCall(
            source_turn_id='a1',
            source_call_id='p',
            name='T',
            input={'command': 'p'},
            outcome='denied',
            denied_by='policy',
        ),
        ToolCall(source_turn_id='a1', source_call_id='n', name='T', input={'command': 'n'}, outcome='denied'),
        ToolCall(source_turn_id='a1', source_call_id='i', name='T', input={'command': 'i'}, outcome='interrupted'),
        ToolCall(source_turn_id='a1', source_call_id='e', name='T', input={'command': 'e'}, outcome='error'),
        ToolCall(source_turn_id='a1', source_call_id='u', name='T', input={'command': 'u'}),
    ]
    turn = Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text='x')
    session(db, sid, extra=[turn, *calls])
    out = show(capsys, 'abcdef12')[1]
    for want in ('p [DENIED(policy)]', 'n [DENIED]', 'i [INTERRUPTED]', 'e [error]', 'u [unknown]'):
        assert want in out


def test_unknown_and_ambiguous_prefix(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    session(db, 'abc111')
    session(db, 'abc222')
    assert show(capsys, 'zzz')[0] == 1
    code, out = show(capsys, 'abc')
    assert code == 2
    assert 'abc111' in out and 'abc222' in out
    assert show(capsys, 'abc1')[0] == 0


def test_escape_never_reaches_output(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = 'esc00000-1'
    session(
        db,
        sid,
        cwd=f'/tmp/{ESC}[31mred',
        title=f'T{ESC}]0;evil\x07itle',
        extra=[
            Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text=f'hi{ESC}[2Jthere\x9b\x07'),
            ToolCall(
                source_turn_id='a1',
                source_call_id='c',
                name='Bash',
                input={'command': f'ls{ESC}[0m'},
                output=f'o{ESC}[1mut',
            ),
        ],
    )
    for argv in ([], ['esc00000'], ['esc00000', '--full']):
        out = show(capsys, *argv)[1]
        assert ESC not in out
        assert '\x9b' not in out
        assert '\x07' not in out
    out = show(capsys, 'esc00000', '--full')[1]
    assert 'hithere' in out
    assert 'ls' in out
    assert 'out' in out


def test_host_filter(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    session(db, 'aaaaaaaa-1', host='hostA')
    session(db, 'bbbbbbbb-2', host='hostB')
    assert firsts(show(capsys, '--host', 'hostB')[1]) == ['bbbbbbbb']
    assert show(capsys, 'aaaaaaaa', '--host', 'hostB')[0] == 1


def test_truncation_and_full(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'long0000-1'
    text = ('x' * 99 + '\n') * 4
    session(db, sid, extra=[Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text=text)])
    prefix = '[--:--:--] assistant: '
    out = show(capsys, 'long0000')[1]
    line = next(ln for ln in out.splitlines() if ln.startswith(prefix))
    assert line.removeprefix(prefix) == text[:300].replace('\n', '⏎')
    assert len(line.removeprefix(prefix)) == 300
    assert text in show(capsys, 'long0000', '--full')[1]


def test_input_summary(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'sum00000-1'
    session(
        db,
        sid,
        extra=[
            Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text='x'),
            ToolCall(source_turn_id='a1', source_call_id='1', name='A', input={'command': 'ls'}),
            ToolCall(source_turn_id='a1', source_call_id='2', name='B', input={'a': 1}),
            ToolCall(source_turn_id='a1', source_call_id='3', name='C', input={'path': 'p', 'query': 'q'}),
            ToolCall(source_turn_id='a1', source_call_id='4', name='D', input={'q': 'z' * 200}),
        ],
    )
    out = show(capsys, 'sum00000')[1].splitlines()
    assert '  → A ls [unknown]' in out
    assert '  → B {"a":1} [unknown]' in out
    assert '  → C p [unknown]' in out
    d = next(ln for ln in out if ln.startswith('  → D '))
    assert len(d.removeprefix('  → D ').removesuffix(' [unknown]')) == 120


def test_parent_header(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    session(db, 'parent00-1')
    session(db, 'child000-1', parent='parent00-1')
    session(db, 'orphan00-1', parent='missing-id')
    assert 'parent: parent00-1' in show(capsys, 'child000')[1]
    assert 'parent: missing-id' in show(capsys, 'orphan00')[1]


def test_null_started_header(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    session(db, 'nostart0-1', started=None)
    out = show(capsys, 'nostart0')[1]
    assert 'started: -' in out
    assert 'ended: -' in out


def test_prefix_is_literal(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    session(db, 'ab%cdefgh')
    session(db, 'abXcdefgh')
    session(db, 'ab_cdefgh')
    session(db, 'abYcdefgh')
    code, out = show(capsys, 'ab%')
    assert code == 0
    assert 'ab%cdefgh' in out
    assert 'abX' not in out
    code, out = show(capsys, 'ab_')
    assert code == 0
    assert 'ab_cdefgh' in out
    assert 'abY' not in out
    assert show(capsys, '%')[0] == 1
    assert show(capsys, '_')[0] == 1


def test_calls_sort_by_id_not_name(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'ord00000-1'
    session(
        db,
        sid,
        extra=[
            Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text='x'),
            ToolCall(source_turn_id='a1', source_call_id='w', name='Write', input={'command': 'first'}),
            ToolCall(source_turn_id='a1', source_call_id='b', name='Bash', input={'command': 'second'}),
        ],
    )
    out = show(capsys, 'ord00000')[1]
    assert out.index('→ Write first') < out.index('→ Bash second')


def test_strip_before_truncate(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    sid = 'cut00000-1'
    session(
        db,
        sid,
        extra=[
            Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text=f'{ESC}[31m' + 'x' * 400),
            ToolCall(source_turn_id='a1', source_call_id='c', name='T', input={'command': f'{ESC}[31m' + 'y' * 200}),
        ],
    )
    out = show(capsys, 'cut00000')[1]
    assert f'assistant: {"x" * 300}\n' in out
    assert f'→ T {"y" * 120} [unknown]' in out


def test_negative_limit_is_usage_error(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(['show', '--limit', '-1'])
    assert exc.value.code == 2
    assert 'limit' in capsys.readouterr().err


def test_non_ascii_non_string_summary(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    sid = 'uni00000-1'
    session(
        db,
        sid,
        extra=[
            Turn(source_session_id=sid, source_turn_id='a1', seq=1, role='assistant', text='x'),
            ToolCall(source_turn_id='a1', source_call_id='c', name='T', input={'command': ['é']}),
        ],
    )
    assert '→ T ["é"] [unknown]' in show(capsys, 'uni00000')[1]
