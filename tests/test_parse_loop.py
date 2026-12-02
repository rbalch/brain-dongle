import json
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest

from brain_dongle import store
from brain_dongle.records import ParseContext, Session, ToolCall, Turn
from tests.conftest import CliEnv
from tests.test_land import count, ingest, write

TABLES: tuple[LiteralString, ...] = ('sessions', 'turns', 'tool_calls')

GOOD = json.dumps(
    [
        {'kind': 'session', 'id': 's1'},
        {'kind': 'turn', 'session': 's1', 'id': 't1'},
        {'kind': 'call', 'turn': 't1', 'id': 'c1'},
    ]
)


def counts(db: psycopg.Connection) -> list[int]:
    return [count(db, t) for t in TABLES]


def test_parse_error_is_isolated(db: psycopg.Connection, cli_env: CliEnv, fake_parser: object) -> None:
    write(cli_env, 'hostA/fake/good.json', GOOD)
    write(cli_env, 'hostA/fake/bad.json', json.dumps([{'kind': 'session', 'id': 'b'}, {'kind': 'boom'}]))
    assert ingest(cli_env) == 0
    row = db.execute('select status, parse_errors, files_parsed from ingest_runs').fetchone()
    assert row == ('ok', 1, 1)
    bad = db.execute("select parse_error is not null, parsed_at is null from file_versions where rel_path = 'bad.json'")
    assert bad.fetchone() == (True, True)
    good = db.execute("select parsed_at is not null from file_versions where rel_path = 'good.json'")
    assert good.fetchone() == (True,)
    assert counts(db) == [1, 1, 1]  # the bad file's session rolled back with it
    # a failed file is not retried without --reparse
    assert ingest(cli_env) == 0
    assert db.execute('select count(*) from file_versions where parse_error is not null').fetchone() == (1,)
    assert db.execute('select parse_errors from ingest_runs order by id desc limit 1').fetchone() == (0,)


def test_failure_after_a_body_succeeds_rolls_back(db: psycopg.Connection, cli_env: CliEnv, fake_parser: object) -> None:
    items = [
        {'kind': 'session', 'id': 's1'},
        {'kind': 'turn', 'session': 's1', 'id': 't1'},
        {'kind': 'call', 'turn': 'missing', 'id': 'c1'},
    ]
    write(cli_env, 'hostA/fake/bad.json', json.dumps(items))
    assert ingest(cli_env) == 0
    assert counts(db) == [0, 0, 0]
    assert db.execute('select parse_error is not null from file_versions').fetchone() == (True,)


def test_reparse_twice_gives_same_counts(db: psycopg.Connection, cli_env: CliEnv, fake_parser: object) -> None:
    write(cli_env, 'hostA/fake/good.json', GOOD)
    write(cli_env, 'hostB/fake/good.json', GOOD.replace('s1', 's2').replace('t1', 't2').replace('c1', 'c2'))
    assert ingest(cli_env) == 0
    first = counts(db)
    assert first == [2, 2, 2]
    for _ in range(2):
        assert ingest(cli_env, '--reparse', '--source', 'fake') == 0
        assert counts(db) == first
    assert count(db, 'ingest_runs') == 3


def test_reparse_deletes_shell_commands_through_file_version(
    db: psycopg.Connection, cli_env: CliEnv, fake_parser: object
) -> None:
    write(
        cli_env, 'hostA/fake/cmds.json', json.dumps([{'kind': 'command', 'id': 'k1'}, {'kind': 'command', 'id': 'k2'}])
    )
    assert ingest(cli_env) == 0
    assert count(db, 'shell_commands') == 2
    assert ingest(cli_env, '--reparse', '--source', 'fake') == 0
    assert count(db, 'shell_commands') == 2


def test_reparse_all_sources_clears_errors(db: psycopg.Connection, cli_env: CliEnv, fake_parser: object) -> None:
    write(cli_env, 'hostA/fake/bad.json', json.dumps([{'kind': 'boom'}]))
    assert ingest(cli_env) == 0
    assert ingest(cli_env, '--reparse') == 0
    assert db.execute('select count(*) from ingest_runs where parse_errors = 1').fetchone() == (2,)


def test_source_without_reparse_is_an_argparse_error(cli_env: CliEnv) -> None:
    with pytest.raises(SystemExit) as exc:
        ingest(cli_env, '--source', 'fake')
    assert exc.value.code == 2


def test_unaccepted_file_is_parsed_with_no_records(
    db: psycopg.Connection, cli_env: CliEnv, fake_parser: object
) -> None:
    write(cli_env, 'hostA/fake/notes.txt', 'hello')
    assert ingest(cli_env) == 0
    assert db.execute('select parsed_at is not null, parse_error from file_versions').fetchone() == (True, None)
    assert counts(db) == [0, 0, 0]


def test_source_without_parser_stays_unparsed(db: psycopg.Connection, cli_env: CliEnv) -> None:
    write(cli_env, 'hostA/nomodule/x.jsonl', 'x')
    assert ingest(cli_env) == 0
    assert db.execute('select parsed_at, parse_error from file_versions').fetchone() == (None, None)
    assert db.execute('select parse_errors from ingest_runs').fetchone() == (0,)


def test_parent_session_links_when_parent_arrives_later(
    db: psycopg.Connection, cli_env: CliEnv, fake_parser: object
) -> None:
    write(cli_env, 'hostA/fake/a-child.json', json.dumps([{'kind': 'session', 'id': 'child', 'parent': 'main'}]))
    assert ingest(cli_env) == 0
    assert db.execute('select parent_session_id from sessions').fetchone() == (None,)
    assert db.execute("select meta->>'parent_source_session_id' from sessions").fetchone() == ('main',)
    write(cli_env, 'hostA/fake/b-main.json', json.dumps([{'kind': 'session', 'id': 'main'}]))
    assert ingest(cli_env) == 0
    row = db.execute(
        'select c.parent_session_id = p.id from sessions c, sessions p '
        "where c.source_session_id = 'child' and p.source_session_id = 'main'"
    ).fetchone()
    assert row == (True,)


def make_ctx(db: psycopg.Connection) -> ParseContext:
    db.execute("insert into raw_files values ('abc', 1, 'ab/abc')")
    row = db.execute(
        "insert into file_versions (host, source, rel_path, sha256) values ('h', 'fake', 'p', 'abc') returning id"
    ).fetchone()
    assert row is not None
    return ParseContext(host='h', source='fake', rel_path='p', file_version_id=row[0])


def test_store_upsert_is_idempotent_and_checks_parents(db: psycopg.Connection) -> None:
    ctx = make_ctx(db)
    records = [
        Session(source_session_id='s'),
        Turn(source_session_id='s', source_turn_id='t', seq=0, role='user'),
        ToolCall(source_turn_id='t', source_call_id='c', name='Bash'),
    ]
    with db.transaction():
        store.upsert(db, ctx, records)
    with db.transaction():
        store.upsert(db, ctx, records)
    assert counts(db) == [1, 1, 1]
    with pytest.raises(store.MissingParentError), db.transaction():
        store.upsert(db, ctx, [Turn(source_session_id='nope', source_turn_id='t9', seq=0, role='user')])
    with pytest.raises(store.MissingParentError), db.transaction():
        store.upsert(db, ctx, [ToolCall(source_turn_id='nope', source_call_id='c9', name='Bash')])


def test_nul_in_a_parse_error_message_is_stored(db: psycopg.Connection, cli_env: CliEnv, fake_parser: object) -> None:
    write(cli_env, 'hostA/fake/bad.json', json.dumps([{'kind': 'nulerr'}]))
    assert ingest(cli_env) == 0
    row = db.execute('select parse_error from file_versions').fetchone()
    assert row is not None
    assert row[0].startswith('ValueError: bad')
    assert db.execute('select status, parse_errors from ingest_runs').fetchone() == ('ok', 1)


def test_store_replaces_nul_at_any_depth(db: psycopg.Connection) -> None:
    ctx = make_ctx(db)
    records = [
        Session(source_session_id='s', title='t\x00', meta={'k\x00': ['a\x00', {'n': 'b\x00'}]}),
        Turn(source_session_id='s', source_turn_id='t', seq=0, role='user', text='a\x00b', raw={'x': ['y\x00']}),
    ]
    with db.transaction():
        store.upsert(db, ctx, records)
    session = db.execute('select title, meta from sessions').fetchone()
    assert session == ('t�', {'k�': ['a�', {'n': 'b�'}]})
    assert db.execute('select text, raw from turns').fetchone() == ('a�b', {'x': ['y�']})


def test_other_import_errors_become_parse_errors(
    db: psycopg.Connection, cli_env: CliEnv, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from brain_dongle import parsers

    plug = tmp_path / 'plug'
    plug.mkdir()
    (plug / 'broken.py').write_text('import brain_dongle_no_such_dependency\n')
    monkeypatch.setattr(parsers, '__path__', [*parsers.__path__, str(plug)])
    write(cli_env, 'hostA/broken/x.jsonl', 'x')
    write(cli_env, 'hostA/broken/y.jsonl', 'y')
    assert ingest(cli_env) == 0
    rows = db.execute('select parse_error from file_versions').fetchall()
    assert len(rows) == 2
    assert all('brain_dongle_no_such_dependency' in r[0] for r in rows)
    assert db.execute('select status, parse_errors from ingest_runs').fetchone() == ('ok', 2)
