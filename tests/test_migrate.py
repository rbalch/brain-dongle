import shutil
from importlib import resources
from pathlib import Path
from typing import LiteralString

import psycopg
import pytest
from psycopg import errors

from brain_dongle.db import default_migrations_dir, migrate
from tests.conftest import assert_test_db, reset_schema
from tests.test_lessons import mk_lesson

TS = 'timestamp with time zone'

# table -> {column: nullable}
EXPECTED: dict[str, dict[str, bool]] = {
    'practice_prompts': {
        'id': False,
        'parent_id': True,
        'instruction': False,
        'content_hash': False,
        'created_at': False,
    },
    'practice_predictions': {
        'id': False,
        'case_id': False,
        'fingerprint': False,
        'model': False,
        'prompt_id': False,
        'probability_allow': True,
        'result': False,
        'latency_ms': False,
        'created_at': False,
    },
    'practice_tags': {
        'id': False,
        'case_id': False,
        'revision': False,
        'answer': True,
        'reason': True,
        'batch_id': True,
        'reverses': True,
        'created_at': False,
    },
    'practice_tag_state': {
        'singleton': False,
        'batch_id': False,
        'case_ids': False,
        'position': False,
        'generation': False,
        'skipped': False,
        'prompt_id': True,
    },
    'decision_advice_inputs': {
        'id': False,
        'fingerprint': False,
        'policy_id': False,
        'model': False,
        'episode_id': False,
        'judge_key': True,
        'verdict': True,
        'judge_model': True,
        'snapshot': False,
        'completed_at': True,
    },
    'raw_files': {'sha256': False, 'size': False, 'archive_path': False, 'first_seen': False},
    'file_versions': {
        'id': False,
        'host': False,
        'source': False,
        'rel_path': False,
        'sha256': False,
        'seen_at': False,
        'parsed_at': True,
        'parse_error': True,
    },
    'ships': {'host': False, 'shipped_at': False, 'shipper_version': True, 'sources': False},
    'ingest_runs': {
        'id': False,
        'started_at': False,
        'finished_at': True,
        'status': False,
        'files_landed': False,
        'files_parsed': False,
        'parse_errors': False,
        'error': True,
    },
    'alerts': {'id': False, 'sent_at': False, 'kind': False, 'host': True, 'message': False, 'delivered': False},
    'sessions': {
        'id': False,
        'source': False,
        'source_session_id': False,
        'host': False,
        'parent_session_id': True,
        'cwd': True,
        'git_branch': True,
        'model': True,
        'title': True,
        'started_at': True,
        'ended_at': True,
        'file_version_id': False,
        'meta': True,
    },
    'turns': {
        'id': False,
        'session_id': False,
        'source': False,
        'source_turn_id': False,
        'parent_source_turn_id': True,
        'seq': False,
        'role': False,
        'ts': True,
        'text': True,
        'interrupted': False,
        'model': True,
        'file_version_id': False,
        'line': True,
        'raw': True,
    },
    'tool_calls': {
        'id': False,
        'turn_id': False,
        'source': False,
        'source_call_id': False,
        'name': False,
        'input': True,
        'output': True,
        'is_error': True,
        'outcome': False,
        'denied_by': True,
        'ts': True,
        'file_version_id': False,
        'line': True,
    },
    'pull_attempts': {
        'id': False,
        'host': False,
        'started_at': False,
        'finished_at': True,
        'status': False,
        'error': True,
    },
    'shell_commands': {
        'id': False,
        'host': False,
        'source_command_id': False,
        'ts': False,
        'duration_ms': True,
        'exit_code': True,
        'command': False,
        'cwd': True,
        'shell_session': True,
        'hostname': True,
        'deleted_at': True,
        'file_version_id': False,
    },
}


def one(db: psycopg.Connection, sql: LiteralString, params: tuple = ()) -> tuple:
    row = db.execute(sql, params).fetchone()
    assert row is not None
    return row


def seed_file_version(db: psycopg.Connection) -> int:
    db.execute("insert into raw_files (sha256, size, archive_path) values ('abc', 1, '/a') on conflict do nothing")
    row = one(
        db, "insert into file_versions (host, source, rel_path, sha256) values ('h', 'claude', 'p', 'abc') returning id"
    )
    return row[0]


def seed_session(db: psycopg.Connection, fv: int, sid: str = 's1') -> int:
    row = one(
        db,
        "insert into sessions (source, source_session_id, host, file_version_id) values ('claude', %s, 'h', %s)"
        ' returning id',
        (sid, fv),
    )
    return row[0]


def seed_turn(
    db: psycopg.Connection, session: int, fv: int, tid: str = 't1', role: str = 'user', interrupted: bool = False
) -> int:
    row = one(
        db,
        'insert into turns (session_id, source, source_turn_id, seq, role, interrupted, file_version_id)'
        " values (%s, 'claude', %s, 0, %s, %s, %s) returning id",
        (session, tid, role, interrupted, fv),
    )
    return row[0]


def seed_call(
    db: psycopg.Connection, turn: int, fv: int, cid: str = 'c1', outcome: str = 'ok', denied_by: str | None = None
) -> None:
    db.execute(
        'insert into tool_calls (turn_id, source, source_call_id, name, outcome, denied_by, file_version_id)'
        " values (%s, 'claude', %s, 'Bash', %s, %s, %s)",
        (turn, cid, outcome, denied_by, fv),
    )


def shipped_versions() -> list[str]:
    return sorted(p.stem for p in default_migrations_dir().glob('*.sql'))


def test_migrate_applies_then_noop(db: psycopg.Connection) -> None:
    versions = [r[0] for r in db.execute('select version from schema_migrations').fetchall()]
    assert versions == shipped_versions()
    assert '0003_episodes' in versions
    assert migrate(db, default_migrations_dir()) == []


def test_migrate_on_empty_db_returns_applied(fresh_db: psycopg.Connection) -> None:
    reset_schema(fresh_db)
    assert migrate(fresh_db, default_migrations_dir()) == shipped_versions()
    assert migrate(fresh_db, default_migrations_dir()) == []


def test_training_sets_migration(db: psycopg.Connection) -> None:
    assert '0026_training_sets' in shipped_versions()
    assert one(db, 'select count(*) from training_sets') == (0,)
    assert one(db, 'select count(*) from training_examples') == (0,)


def test_lesson_outcomes_migration_preserves_legacy_serves(fresh_db: psycopg.Connection, tmp_path: Path) -> None:
    version = '0024_lesson_outcomes'
    reset_schema(fresh_db)
    for path in default_migrations_dir().glob('*.sql'):
        if path.stem < version:
            shutil.copy(path, tmp_path)
    migrate(fresh_db, tmp_path)
    lesson = mk_lesson(fresh_db, 'Use an index.')
    serve = one(fresh_db, "insert into serves (tool, via, cwd) values ('cli', 'prime', '/tmp/demo') returning id")[0]
    fresh_db.execute('insert into serve_lessons (serve_id, lesson_id, position) values (%s, %s, 1)', (serve, lesson))

    assert version in migrate(fresh_db, default_migrations_dir())
    assert migrate(fresh_db, default_migrations_dir()) == []
    assert one(fresh_db, 'select serve_id, lesson_id, position, lesson_snapshot from serve_lessons') == (
        serve,
        lesson,
        1,
        None,
    )
    assert one(fresh_db, 'select count(*) from lesson_outcomes') == (0,)


TYPES: dict[str, dict[str, str]] = {
    'practice_prompts': {
        'id': 'bigint',
        'parent_id': 'bigint',
        'instruction': 'text',
        'content_hash': 'text',
        'created_at': TS,
    },
    'practice_predictions': {
        'id': 'bigint',
        'case_id': 'text',
        'fingerprint': 'text',
        'model': 'text',
        'prompt_id': 'bigint',
        'probability_allow': 'double precision',
        'result': 'text',
        'latency_ms': 'double precision',
        'created_at': TS,
    },
    'practice_tags': {
        'id': 'bigint',
        'case_id': 'text',
        'revision': 'integer',
        'answer': 'text',
        'reason': 'text',
        'batch_id': 'uuid',
        'reverses': 'integer',
        'created_at': TS,
    },
    'practice_tag_state': {
        'singleton': 'boolean',
        'batch_id': 'uuid',
        'case_ids': 'ARRAY',
        'position': 'integer',
        'generation': 'bigint',
        'skipped': 'ARRAY',
        'prompt_id': 'bigint',
    },
    'decision_advice_inputs': {
        'id': 'bigint',
        'fingerprint': 'text',
        'policy_id': 'bigint',
        'model': 'text',
        'episode_id': 'bigint',
        'judge_key': 'text',
        'verdict': 'text',
        'judge_model': 'text',
        'snapshot': 'jsonb',
        'completed_at': TS,
    },
    'raw_files': {'sha256': 'text', 'size': 'bigint', 'archive_path': 'text', 'first_seen': TS},
    'file_versions': {
        'id': 'bigint',
        'host': 'text',
        'source': 'text',
        'rel_path': 'text',
        'sha256': 'text',
        'seen_at': TS,
        'parsed_at': TS,
        'parse_error': 'text',
    },
    'ships': {'host': 'text', 'shipped_at': TS, 'shipper_version': 'text', 'sources': 'jsonb'},
    'ingest_runs': {
        'id': 'bigint',
        'started_at': TS,
        'finished_at': TS,
        'status': 'text',
        'files_landed': 'integer',
        'files_parsed': 'integer',
        'parse_errors': 'integer',
        'error': 'text',
    },
    'alerts': {
        'id': 'bigint',
        'sent_at': TS,
        'kind': 'text',
        'host': 'text',
        'message': 'text',
        'delivered': 'boolean',
    },
    'sessions': {
        'id': 'bigint',
        'source': 'text',
        'source_session_id': 'text',
        'host': 'text',
        'parent_session_id': 'bigint',
        'cwd': 'text',
        'git_branch': 'text',
        'model': 'text',
        'title': 'text',
        'started_at': TS,
        'ended_at': TS,
        'file_version_id': 'bigint',
        'meta': 'jsonb',
    },
    'turns': {
        'id': 'bigint',
        'session_id': 'bigint',
        'source': 'text',
        'source_turn_id': 'text',
        'parent_source_turn_id': 'text',
        'seq': 'integer',
        'role': 'text',
        'ts': TS,
        'text': 'text',
        'interrupted': 'boolean',
        'model': 'text',
        'file_version_id': 'bigint',
        'line': 'integer',
        'raw': 'jsonb',
    },
    'tool_calls': {
        'id': 'bigint',
        'turn_id': 'bigint',
        'source': 'text',
        'source_call_id': 'text',
        'name': 'text',
        'input': 'jsonb',
        'output': 'text',
        'is_error': 'boolean',
        'outcome': 'text',
        'denied_by': 'text',
        'ts': TS,
        'file_version_id': 'bigint',
        'line': 'integer',
    },
    'decision_screen_scores': {
        'id': 'bigint',
        'cohort_id': 'bigint',
        'policy_id': 'bigint',
        'provider': 'text',
        'model': 'text',
        'questions': 'jsonb',
        'valid_count': 'integer',
        'created_at': TS,
    },
    'decision_screen_activations': {'id': 'bigint', 'score_id': 'bigint', 'created_at': TS},
    'decision_screen_skips': {
        'episode_id': 'bigint',
        'dream_model': 'text',
        'dream_prompt_version': 'text',
        'prediction_id': 'bigint',
    },
    'pull_attempts': {
        'id': 'bigint',
        'host': 'text',
        'started_at': TS,
        'finished_at': TS,
        'status': 'text',
        'error': 'text',
    },
    'shell_commands': {
        'id': 'bigint',
        'host': 'text',
        'source_command_id': 'text',
        'ts': TS,
        'duration_ms': 'bigint',
        'exit_code': 'integer',
        'command': 'text',
        'cwd': 'text',
        'shell_session': 'text',
        'hostname': 'text',
        'deleted_at': TS,
        'file_version_id': 'bigint',
    },
}

UNIQUE_KEYS: dict[str, set[tuple[str, ...]]] = {
    'console_watch': {('settings',)},
    'console_review': {('assignment',), ('proposal',), ('post_id',)},
    'console_review_claim': {('assignment',)},
    'console_item': {('watch', 'kind')},
    'console_attempt': {('item', 'revision')},
    'practice_prompts': {('content_hash',)},
    'practice_tags': {('case_id', 'revision'), ('case_id', 'reverses')},
    'practice_cases': {('origin', 'host', 'source', 'native_session', 'native_id')},
    'decision_advice_inputs': {('fingerprint',)},
    'file_versions': {('host', 'source', 'rel_path', 'sha256')},
    'sessions': {('source', 'source_session_id')},
    'turns': {('source', 'source_turn_id')},
    'tool_calls': {('source', 'source_call_id')},
    'shell_commands': {('host', 'source_command_id')},
    'episodes': {('ask_turn_id',)},
    'approval_hosts': {('credential_hash',)},
    'approval_projects': {('trust_id',)},
    'approval_rules': {('trust_id', 'relative_cwd', 'action')},
    'decision_events': {('host', 'kind', 'source_id')},
    'decision_cases': {('event_id',)},
    'decision_policies': {('version',)},
    'decision_predictions': {('case_id',)},
    'decision_labels': {('case_id', 'source', 'id'), ('prior_id',)},
    'decision_case_revisions': {('case_id', 'id'), ('case_id', 'fingerprint')},
    'training_sets': {('manifest_hash',)},
    'lesson_outcomes': {('serve_id', 'lesson_id', 'episode_id')},
    'decision_screen_skips': {('prediction_id',)},
}

PRIMARY_KEYS: dict[str, tuple[str, ...]] = {
    'console_watch': ('id',),
    'console_box': ('id',),
    'console_job': ('id',),
    'console_job_event': ('id',),
    'console_request': ('id',),
    'console_coverage': ('id',),
    'console_review': ('coverage', 'pr', 'head'),
    'console_review_event': ('coverage', 'event'),
    'console_worker': ('workspace', 'channel', 'owner'),
    'console_launch': ('box',),
    'console_start': ('id',),
    'console_review_claim': ('fingerprint',),
    'console_start_message': ('box', 'stamp'),
    'console_item': ('id',),
    'console_revision': ('item', 'revision'),
    'console_attempt': ('request_id',),
    'practice_prompts': ('id',),
    'practice_predictions': ('id',),
    'practice_tags': ('id',),
    'practice_tag_state': ('singleton',),
    'practice_cases': ('id',),
    'practice_case_outcomes': ('case_id', 'fingerprint'),
    'decision_advice_inputs': ('id',),
    'approval_hosts': ('host',),
    'approval_projects': ('host', 'common_dir'),
    'raw_files': ('sha256',),
    'file_versions': ('id',),
    'ships': ('host', 'shipped_at'),
    'ingest_runs': ('id',),
    'alerts': ('id',),
    'pull_attempts': ('id',),
    'sessions': ('id',),
    'turns': ('id',),
    'tool_calls': ('id',),
    'shell_commands': ('id',),
    'decision_labels': ('id',),
    'decision_case_revisions': ('id',),
    'decision_extraction_scans': ('fingerprint',),
    'training_sets': ('id',),
    'training_examples': ('set_id', 'case_id'),
    'decision_screen_scores': ('id',),
    'decision_screen_activations': ('id',),
    'decision_screen_skips': ('episode_id', 'dream_model', 'dream_prompt_version'),
}


def key_columns(db: psycopg.Connection, contype: str) -> dict[str, set[tuple[str, ...]]]:
    rows = db.execute(
        'select c.conrelid::regclass::text, array(select a.attname::text from unnest(c.conkey) with ordinality k(n, o)'
        ' join pg_attribute a on a.attrelid = c.conrelid and a.attnum = k.n order by k.o)'
        ' from pg_constraint c where c.contype = %s and c.connamespace = current_schema()::text::regnamespace',
        (contype,),
    ).fetchall()
    found: dict[str, set[tuple[str, ...]]] = {}
    for table, cols in rows:
        found.setdefault(table, set()).add(tuple(cols))
    return found


def test_column_types(db: psycopg.Connection) -> None:
    rows = db.execute(
        'select table_name, column_name, data_type from information_schema.columns where table_schema = current_schema()'
    ).fetchall()
    actual: dict[str, dict[str, str]] = {}
    for table, column, data_type in rows:
        actual.setdefault(table, {})[column] = data_type
    for table, columns in TYPES.items():
        assert actual[table] == columns, table


def test_primary_and_unique_keys(db: psycopg.Connection) -> None:
    primary = key_columns(db, 'p')
    for table, cols in PRIMARY_KEYS.items():
        assert primary[table] == {cols}, table
    unique = key_columns(db, 'u')
    for table in set(TYPES) | set(unique):
        assert unique.get(table, set()) == UNIQUE_KEYS.get(table, set()), table


def test_click_events_use_host_and_namespace_in_deduplication_key(db: psycopg.Connection) -> None:
    assert key_columns(db, 'p')['approval_click_events'] == {('namespace', 'host', 'kind', 'event_id')}


def test_parent_session_fk_sets_null(db: psycopg.Connection) -> None:
    row = one(
        db,
        "select confdeltype from pg_constraint where conrelid = 'sessions'::regclass and contype = 'f'"
        " and conkey = (select array_agg(attnum) from pg_attribute where attrelid = 'sessions'::regclass"
        " and attname = 'parent_session_id')",
    )
    assert row[0] == 'n'
    fv = seed_file_version(db)
    parent = seed_session(db, fv, 'p')
    child = one(
        db,
        'insert into sessions (source, source_session_id, host, file_version_id, parent_session_id)'
        " values ('claude', 'c', 'h', %s, %s) returning id",
        (fv, parent),
    )[0]
    db.execute('delete from sessions where id = %s', (parent,))
    assert one(db, 'select parent_session_id from sessions where id = %s', (child,))[0] is None


def test_failed_migration_rolls_back_alone(fresh_db: psycopg.Connection, tmp_path: Path) -> None:
    shutil.copy(default_migrations_dir() / '0001_m1.sql', tmp_path / '0001_m1.sql')
    reset_schema(fresh_db)
    (tmp_path / '0002_bad.sql').write_text('create table half (x int); select 1/0;')
    (tmp_path / '0003_after.sql').write_text('create table after (x int);')
    with pytest.raises(errors.DivisionByZero):
        migrate(fresh_db, tmp_path)
    assert one(fresh_db, "select to_regclass('half')")[0] is None
    assert one(fresh_db, "select to_regclass('after')")[0] is None
    assert [r[0] for r in fresh_db.execute('select version from schema_migrations')] == ['0001_m1']


def test_migration_and_its_record_commit_together(fresh_db: psycopg.Connection, tmp_path: Path) -> None:
    # The file succeeds, then the runner's own bookkeeping insert fails (the file already took the version).
    # Without a per-file transaction, `half` would stay behind even though the migration is not recorded.
    shutil.copy(default_migrations_dir() / '0001_m1.sql', tmp_path / '0001_m1.sql')
    reset_schema(fresh_db)
    (tmp_path / '0002_dup.sql').write_text(
        "create table half (x int); insert into schema_migrations (version) values ('0002_dup');"
    )
    with pytest.raises(errors.UniqueViolation):
        migrate(fresh_db, tmp_path)
    assert one(fresh_db, "select to_regclass('half')")[0] is None
    assert [r[0] for r in fresh_db.execute('select version from schema_migrations')] == ['0001_m1']


def test_columns_and_nullability(db: psycopg.Connection) -> None:
    rows = db.execute(
        'select table_name, column_name, is_nullable from information_schema.columns where table_schema = current_schema()'
    ).fetchall()
    actual: dict[str, dict[str, bool]] = {}
    for table, column, nullable in rows:
        actual.setdefault(table, {})[column] = nullable == 'YES'
    for table, columns in EXPECTED.items():
        assert actual[table] == columns, table
    views = [
        r[0]
        for r in db.execute('select table_name from information_schema.views where table_schema = current_schema()')
    ]
    assert 'corrections' in views


def test_unique_session(db: psycopg.Connection) -> None:
    fv = seed_file_version(db)
    seed_session(db, fv)
    with pytest.raises(errors.UniqueViolation):
        seed_session(db, fv)


def test_check_constraints(db: psycopg.Connection) -> None:
    fv = seed_file_version(db)
    session = seed_session(db, fv)
    turn = seed_turn(db, session, fv)
    db.commit()
    with pytest.raises(errors.CheckViolation):
        seed_call(db, turn, fv, 'x1', outcome='bogus')
    db.rollback()
    with pytest.raises(errors.CheckViolation):
        seed_turn(db, session, fv, 'bad', role='bogus')
    db.rollback()
    with pytest.raises(errors.CheckViolation):
        seed_call(db, turn, fv, 'x2', outcome='denied', denied_by='bogus')
    db.rollback()
    with pytest.raises(errors.CheckViolation):
        db.execute("insert into ingest_runs (status) values ('bogus')")
    with pytest.raises(errors.CheckViolation):
        db.execute("insert into pull_attempts (host, started_at, status) values ('h', now(), 'bogus')")


def test_cascade_delete(db: psycopg.Connection) -> None:
    fv = seed_file_version(db)
    session = seed_session(db, fv)
    seed_call(db, seed_turn(db, session, fv), fv)
    db.execute('delete from sessions where id = %s', (session,))
    assert one(db, 'select count(*) from turns')[0] == 0
    assert one(db, 'select count(*) from tool_calls')[0] == 0


def test_turn_fk_to_file_versions(db: psycopg.Connection) -> None:
    fv = seed_file_version(db)
    session = seed_session(db, fv)
    with pytest.raises(errors.ForeignKeyViolation):
        seed_turn(db, session, fv + 1000)


def test_raw_files_first_seen_default(db: psycopg.Connection) -> None:
    db.execute("insert into raw_files (sha256, size, archive_path) values ('z', 1, '/z')")
    row = one(db, "select first_seen is not null and first_seen <= now() from raw_files where sha256 = 'z'")
    assert row[0] is True


def test_corrections_view(db: psycopg.Connection) -> None:
    fv = seed_file_version(db)
    session = seed_session(db, fv)
    turn = seed_turn(db, session, fv, 't1')
    seed_turn(db, session, fv, 't2', interrupted=True)
    seed_call(db, turn, fv, 'c1', outcome='denied', denied_by='user')
    seed_call(db, turn, fv, 'c2', outcome='interrupted')
    seed_call(db, turn, fv, 'c3', outcome='ok')
    seed_call(db, turn, fv, 'c4', outcome='error')
    seed_call(db, turn, fv, 'c5', outcome='unknown')
    rows = db.execute('select kind, count(*) from corrections group by kind').fetchall()
    assert dict(rows) == {'denied_call': 1, 'interrupted_call': 1, 'interrupted_turn': 1}
    assert one(db, 'select count(*) from corrections')[0] == 3
    ids = {r[0] for r in db.execute("select tool_call_id from corrections where kind <> 'interrupted_turn'")}
    assert ids == {r[0] for r in db.execute("select id from tool_calls where outcome in ('denied', 'interrupted')")}
    plain_turn = one(db, "select id from turns where source_turn_id = 't1'")[0]
    assert (
        db.execute(
            "select 1 from corrections where kind = 'interrupted_turn' and turn_id = %s", (plain_turn,)
        ).fetchone()
        is None
    )
    cols = [d.name for d in db.execute('select * from corrections').description or []]
    assert cols == ['kind', 'source', 'session_id', 'turn_id', 'tool_call_id', 'ts', 'denied_by']


def test_default_migrations_dir_has_0001() -> None:
    assert (Path(default_migrations_dir()) / '0001_m1.sql').is_file()
    assert resources.files('brain_dongle').joinpath('migrations', '0001_m1.sql').is_file()


def test_assert_test_db() -> None:
    assert_test_db('postgresql:///braindongle_test')
    for bad in ('postgresql:///braindongle', 'postgresql://u:p@h/braindongle?x=1'):
        with pytest.raises(pytest.UsageError):
            assert_test_db(bad)


def test_reset_schema_refuses_a_schema_that_is_not_a_test_schema() -> None:
    import secrets

    from psycopg import sql

    from brain_dongle.db import connect
    from tests.conftest import base_url, schema_url

    name = f'x_guard_{secrets.token_hex(3)}'
    ident = sql.Identifier(name)
    with connect(base_url()) as admin:
        admin.execute(sql.SQL('create schema {}').format(ident))
        try:
            admin.execute(sql.SQL('create table {}.marker (x int)').format(ident))
            with connect(schema_url(name)) as conn, pytest.raises(AssertionError, match='refusing to reset'):
                reset_schema(conn)
            row = admin.execute('select to_regclass(%s)', (f'{name}.marker',)).fetchone()
            assert row is not None
            assert row[0] is not None  # the schema and its table survived
        finally:
            admin.execute(sql.SQL('drop schema if exists {} cascade').format(ident))


def test_0011_applies_on_top_of_0010_and_existing_rows_get_zero(fresh_db: psycopg.Connection, tmp_path: Path) -> None:
    for path in default_migrations_dir().glob('*.sql'):
        if path.stem < '0011':
            shutil.copy(path, tmp_path / path.name)
    reset_schema(fresh_db)
    assert migrate(fresh_db, tmp_path)[-1] == '0010_dream_runs'
    fresh_db.execute("insert into dream_runs (status, model, prompt_version) values ('ok', 'm', 'r1')")
    fresh_db.execute(
        'insert into reflector_scores (model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared,'
        " lessons_matched, kind_right) values ('m', 'r1', 4, 1, 1, 1, 1, 0, 0, 0)"
    )
    (new,) = [p for p in default_migrations_dir().glob('0011_*.sql')]
    assert new.name == '0011_reflect_failures.sql'
    shutil.copy(new, tmp_path / new.name)
    assert migrate(fresh_db, tmp_path) == ['0011_reflect_failures']
    assert one(fresh_db, 'select episodes_failed from dream_runs')[0] == 0
    assert one(fresh_db, 'select errors from reflector_scores')[0] == 0
    cols = {
        r[0]: (r[1], r[2])
        for r in fresh_db.execute(
            'select column_name, data_type, is_nullable from information_schema.columns'
            " where table_schema = current_schema() and table_name = 'reflect_failures'"
        )
    }
    assert cols == {
        'episode_id': ('bigint', 'NO'),
        'model': ('text', 'NO'),
        'prompt_version': ('text', 'NO'),
        'attempts': ('integer', 'NO'),
        'last_error': ('text', 'NO'),
        'last_failed_at': (TS, 'NO'),
    }


def test_reflect_failures_follow_their_episode_on_delete(db: psycopg.Connection) -> None:
    from tests.test_reflect import seed

    (episode,) = seed(db, ['an ask'])
    db.execute(
        'insert into reflect_failures (episode_id, model, prompt_version, attempts, last_error)'
        " values (%s, 'm', 'r1', 1, 'x')",
        (episode,),
    )
    db.execute('delete from episodes where id = %s', (episode,))
    assert one(db, 'select count(*) from reflect_failures')[0] == 0


def test_0012_pushback_follows_existing_labels_and_scores_get_zero(
    fresh_db: psycopg.Connection, tmp_path: Path
) -> None:
    for path in default_migrations_dir().glob('*.sql'):
        if path.stem < '0012':
            shutil.copy(path, tmp_path / path.name)
    reset_schema(fresh_db)
    assert migrate(fresh_db, tmp_path)[-1] == '0011_reflect_failures'
    fresh_db.execute("insert into gold_labels (episode_id, is_correction, lesson, kind) values (1, true, 'x', 'fact')")
    fresh_db.execute('insert into gold_labels (episode_id, is_correction) values (2, false)')
    fresh_db.execute(
        'insert into reflector_scores (model, prompt_version, labeled, tp, fp, fn, tn, lessons_compared,'
        " lessons_matched, kind_right) values ('m', 'r1', 4, 1, 1, 1, 1, 0, 0, 0)"
    )
    (new,) = [p for p in default_migrations_dir().glob('0012_*.sql')]
    assert new.name == '0012_durable_gold.sql'
    shutil.copy(new, tmp_path / new.name)
    assert migrate(fresh_db, tmp_path) == ['0012_durable_gold']
    assert fresh_db.execute('select episode_id, pushback from gold_labels order by episode_id').fetchall() == [
        (1, True),
        (2, False),
    ]
    assert one(fresh_db, 'select pushback_tp, pushback_fp, pushback_fn from reflector_scores') == (0, 0, 0)
    with pytest.raises(errors.CheckViolation):
        fresh_db.execute('insert into gold_labels (episode_id, is_correction, pushback) values (3, false, true)')


def test_decision_labels_keep_an_append_only_revision_chain(db: psycopg.Connection) -> None:
    event_id = one(
        db,
        'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
        "values ('demo', 'approval', 'synthetic', '{}', 'synthetic') returning id",
    )[0]
    case_id = one(
        db,
        "insert into decision_cases (event_id, kind) values (%s, 'approval') returning id",
        (event_id,),
    )[0]
    first = one(
        db,
        "insert into decision_labels (case_id, source, answer) values (%s, 'review', 'allow') returning id",
        (case_id,),
    )[0]
    correction = one(
        db,
        "insert into decision_labels (case_id, source, answer, prior_id) values (%s, 'review', 'ask', %s) returning id",
        (case_id, first),
    )[0]
    assert db.execute('select id, answer from current_decision_labels').fetchall() == [(correction, 'ask')]
    with pytest.raises(errors.UniqueViolation):
        db.execute(
            "insert into decision_labels (case_id, source, answer, prior_id) values (%s, 'review', 'allow', %s)",
            (case_id, first),
        )
    with pytest.raises(errors.ForeignKeyViolation):
        db.execute(
            "insert into decision_labels (case_id, source, answer, prior_id) values (%s, 'inferred', 'no', %s)",
            (case_id, correction),
        )
    with pytest.raises(errors.RaiseException, match='append-only'):
        db.execute("update decision_labels set answer = 'ask' where id = %s", (first,))
    with pytest.raises(errors.RaiseException, match='append-only'):
        db.execute('delete from decision_labels where id = %s', (correction,))
    assert db.execute('select id, answer from decision_labels order by id').fetchall() == [
        (first, 'allow'),
        (correction, 'ask'),
    ]


def test_decision_runs_migrate_without_approval_host_or_rule_tables(
    fresh_db: psycopg.Connection, tmp_path: Path
) -> None:
    reset_schema(fresh_db)
    for name in ('0018_decisions.sql', '0021_decision_labels.sql'):
        shutil.copy(default_migrations_dir() / name, tmp_path / name)
    assert migrate(fresh_db, tmp_path) == ['0018_decisions', '0021_decision_labels']
    legacy_id = one(
        fresh_db,
        "insert into decision_policies (version, questions) values ('approval-observe-1', '{}') returning id",
    )[0]
    shutil.copy(default_migrations_dir() / '0023_decision_runs.sql', tmp_path / '0023_decision_runs.sql')
    assert migrate(fresh_db, tmp_path) == ['0023_decision_runs']
    assert one(fresh_db, 'select version from decision_policies where id = %s', (legacy_id,)) == ('approval-observe-1',)
    assert one(fresh_db, 'select count(*) from decision_runs') == (0,)
    assert one(fresh_db, "select to_regclass('approval_hosts')") == (None,)


def test_approval_rule_scope_is_unique_and_history_has_a_rule(db: psycopg.Connection) -> None:
    assert ('trust_id', 'relative_cwd', 'action') in key_columns(db, 'u')['approval_rules']
    assert ('rule_id',) in key_columns(db, 'f')['approval_rule_history']


def test_practice_feed_batch_migration_preserves_existing_review(fresh_db: psycopg.Connection, tmp_path: Path) -> None:
    reset_schema(fresh_db)
    for path in default_migrations_dir().glob('*.sql'):
        if path.stem < '0036_practice_feed_batch':
            shutil.copy(path, tmp_path)
    migrate(fresh_db, tmp_path)
    fresh_db.execute(
        'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
        "values ('synthetic','archive','demo','codex','s','c','{}','f')"
    )
    fresh_db.execute("insert into practice_tags (case_id, revision, answer) values ('synthetic',1,'ask')")
    fresh_db.execute(
        'insert into practice_tag_state (batch_id, case_ids, position, skipped) '
        "values ('00000000-0000-0000-0000-000000000001', array['synthetic'], 0, array['synthetic'])"
    )
    shutil.copy(default_migrations_dir() / '0036_practice_feed_batch.sql', tmp_path)
    assert migrate(fresh_db, tmp_path) == ['0036_practice_feed_batch']
    assert migrate(fresh_db, tmp_path) == []
    assert one(fresh_db, 'select case_ids, position, skipped from practice_tag_state') == (
        ['synthetic'],
        0,
        ['synthetic'],
    )
    assert one(fresh_db, 'select case_id, revision, answer from practice_tags') == ('synthetic', 1, 'ask')
    fresh_db.execute(
        'insert into practice_feed_batch_tags values '
        "('00000000-0000-0000-0000-000000000001','synthetic',1,"
        "'00000000-0000-0000-0000-000000000002',true)"
    )
    with pytest.raises(errors.RaiseException, match='append-only'):
        fresh_db.execute('update practice_feed_batch_tags set was_skipped=false')
    with pytest.raises(errors.RaiseException, match='append-only'):
        fresh_db.execute('delete from practice_feed_batch_tags')
    with pytest.raises(errors.ForeignKeyViolation):
        fresh_db.execute(
            'insert into practice_feed_batch_tags values '
            "('00000000-0000-0000-0000-000000000001','synthetic',2,"
            "'00000000-0000-0000-0000-000000000002',true)"
        )
