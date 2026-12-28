"""Count only current, linked archive cases using synthetic calls."""

import json

import pytest
from psycopg.types.json import Jsonb

from brain_dongle import cli, practice_cases, practice_coverage, practice_tags
from tests.test_sr_coverage import record_call, run_json, seed

WRAPPER = {'text': 'await tools.exec_command(private_example)'}
CATEGORIES = ('direct', 'wrappers', 'other_wrappers', 'questions', 'unresolved', 'other')


def add(db, key, name, args, source='codex'):
    db.execute(
        """insert into tool_calls (turn_id, source, source_call_id, name, input, ts, output, file_version_id)
           select turn_id, source, %s, %s, %s, now(), 'private_reply', file_version_id
           from tool_calls where source=%s and source_call_id='synthetic'""",
        (key, name, Jsonb(args), source),
    )


def source_row(report, source='codex', host='desk'):
    machine = next(row for row in report['hosts'] if row['host'] == host)
    return next(row for row in machine['sources'] if row['source'] == source)


def test_one_category_per_linked_dated_call(db, cli_env, capsys):
    seed(db)
    record_call(db, 'laptop', 'claude')
    for key in ('request_user_input', 'request_user_input_async'):
        for prefix in ('', 'functions.'):
            name = prefix + key
            add(db, name, name, {'questions': [{'title': 'one'}, {'title': 'two'}]})
    add(db, 'claude', 'AskUserQuestion', {'questions': [1, 2]}, source='claude')
    add(db, 'wrong-client', 'AskUserQuestion', {})
    add(db, 'code', 'exec', WRAPPER)
    add(db, 'other-code', 'functions.exec', {'text': 'text("tools.shell_command(")'})
    add(db, 'bad', 'exec', {'text': 1})
    add(db, 'shell', 'functions.shell_command', {'command': 'echo synthetic'})
    for key in ('old', 'future', 'undated', 'broken'):
        add(db, key, 'exec', WRAPPER)
    db.execute("update tool_calls set ts=now()-interval '8 days' where source_call_id='old'")
    db.execute("update tool_calls set ts=now()+interval '1 day' where source_call_id='future'")
    db.execute("update tool_calls set ts=null where source_call_id='undated'")
    db.execute("""insert into file_versions(host,source,rel_path,sha256) values ('desk','codex','other','synthetic')""")
    db.execute("""update tool_calls set file_version_id=(select id from file_versions where rel_path='other')
                  where source_call_id='broken'""")
    db.execute(
        """insert into file_versions(host,source,rel_path,sha256) values ('desk','atuin','history','synthetic')"""
    )
    db.execute("""insert into shell_commands(host,source_command_id,ts,command,file_version_id)
                  select host,'shell',now(),'private_example',id from file_versions where source='atuin'""")
    before = source_row(run_json(capsys))['practice']
    assert before['saved'] == before['needs_tags'] == 0
    practice_cases.collect(db, dry_run=False)
    value = run_json(capsys)
    codex = source_row(value)
    counts = codex['practice']
    assert [counts[k] for k in CATEGORIES] == [1, 1, 1, 4, 1, 2]
    assert sum(counts[k] for k in CATEGORIES) == codex['calls']
    assert codex['undated_calls'] == codex['link_gaps'] == 1
    assert counts['saved'] == counts['needs_tags'] == 2
    assert counts['wrapper_candidates'] == 0
    assert source_row(value, 'claude', 'laptop')['practice']['questions'] == 1
    assert source_row(value, 'claude')['practice']['questions'] == 0
    assert source_row(value, 'atuin')['commands'] == 1
    assert 'practice' not in source_row(value, 'atuin')
    assert cli.main(['lab', 'coverage']) == 0
    plain = capsys.readouterr().out
    detail = next(row[-1] for row in practice_coverage.menu_data(value).coverage if row[:2] == ('desk', 'Codex'))
    for output in (plain, detail):
        for key, count in counts.items():
            assert f'{key.replace("_", " ")} {count}' in output.lower()
    for output in (plain, detail, json.dumps(value)):
        assert 'private_' not in output


def reviewed_wrapper(db):
    seed(db)
    add(db, 'code', 'exec', WRAPPER)
    practice_cases.collect(db, dry_run=False)
    batch = practice_tags.Batch(db, resume=False, limit=5)
    (ident,) = db.execute("select id from practice_cases where native_id='code'").fetchone()
    return batch, batch.ids.index(ident)


def test_skip_correction_and_undo_count_the_current_answer_once(db, cli_env, capsys):
    batch, index = reviewed_wrapper(db)
    for pick, candidates in ((2, 0), (0, 1), (1, 1), (None, 1), (None, 0)):
        if pick is None:
            batch.undo()
        else:
            batch.save(index, pick, None, index)
        counts = source_row(run_json(capsys))['practice']
        assert counts['wrapper_candidates'] == candidates
        assert counts['needs_tags'] == 1 - candidates
    assert db.execute('select count(*) from decision_labels').fetchone() == (0,)


@pytest.mark.parametrize(
    'change',
    [
        "delete from tool_calls where source_call_id='code'",
        """update tool_calls set input='{"text":"tools.exec_command(other)"}' where source_call_id='code'""",
        "update practice_cases set fingerprint='different' where native_id='code'",
        """update tool_calls set input=input || '{"client":"claude"}' where source_call_id='code' """,
        """update tool_calls set input=input || '{"tool":"Bash"}' where source_call_id='code' """,
        """update sessions set meta='{"project":"/other"}', cwd='/demo' """,
        "update sessions set git_branch='new-branch'",
        "update turns set role='user'",
        """update turns set raw='{"client_id":"other"}'""",
        """update sessions set meta='{"client_id":"other"}'""",
        "update practice_cases set native_session='other-session' where native_id='code'",
    ],
)
def test_candidates_require_the_original_evidence(db, cli_env, capsys, change):
    batch, index = reviewed_wrapper(db)
    batch.save(index, 1, None, index)
    assert source_row(run_json(capsys))['practice']['wrapper_candidates'] == 1
    db.execute(change)
    row = source_row(run_json(capsys))
    counts = row['practice']
    assert counts['wrapper_candidates'] == counts['saved'] == counts['needs_tags'] == 0
    assert sum(counts[k] for k in CATEGORIES) == row['calls']
    assert db.execute('select answer from practice_tags').fetchone() == ('ask',)
