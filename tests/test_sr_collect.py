"""Synthetic acceptance checks for private practice collection."""

import hashlib

import pytest

from brain_dongle import cli, db
from tests.conftest import CliEnv


def test_empty_collect_is_idempotent(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    for _ in range(2):
        assert cli.main(['lab', 'collect']) == 0
        output = capsys.readouterr().out.lower()
        assert 'new' in output
        assert 'conflict' in output
        assert 'unresolved' in output
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)


def test_dry_run_does_not_write(cli_env: CliEnv) -> None:
    assert cli.main(['lab', 'collect', '--dry-run']) == 0
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)


def seed_calls(cli_env: CliEnv) -> None:
    from psycopg.types.json import Jsonb

    with db.connect(cli_env.url) as conn:
        conn.execute("insert into raw_files (sha256, size, archive_path) values ('synthetic', 1, 'fixture')")
        for source, calls in (
            (
                'codex',
                [
                    ('call-a', 'exec_command', {'cmd': 'pwd', 'workdir': '/synthetic/repo/nested'}),
                    ('call-b', 'exec_command', {'cmd': 'ls', 'workdir': '/synthetic/repo/nested'}),
                ],
            ),
            ('claude', [('call-c', 'Bash', {'command': 'make test'})]),
        ):
            row = conn.execute(
                'insert into file_versions (host, source, rel_path, sha256) values (%s,%s,%s,%s) returning id',
                ('demo', source, source, 'synthetic'),
            ).fetchone()
            assert row is not None
            file_id = row[0]
            row = conn.execute(
                'insert into sessions (source, source_session_id, host, cwd, file_version_id) '
                'values (%s,%s,%s,%s,%s) returning id',
                (source, f'{source}-session', 'demo', '/synthetic/repo/nested', file_id),
            ).fetchone()
            assert row is not None
            session_id = row[0]
            for index, (call_id, name, arguments) in enumerate(calls):
                row = conn.execute(
                    'insert into turns (session_id, source, source_turn_id, seq, role, file_version_id) '
                    'values (%s,%s,%s,%s,%s,%s) returning id',
                    (session_id, source, f'{source}-turn-{index}', index, 'assistant', file_id),
                ).fetchone()
                assert row is not None
                conn.execute(
                    'insert into tool_calls (turn_id, source, source_call_id, name, input, file_version_id) '
                    'values (%s,%s,%s,%s,%s,%s)',
                    (row[0], source, call_id, name, Jsonb(arguments), file_id),
                )


def test_walkthrough(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed_calls(cli_env)
    from psycopg.types.json import Jsonb

    from tests.test_cr_clicks import triple

    request = 'synthetic-request'
    request_hash = hashlib.sha256(request.encode()).hexdigest()
    events = triple('call-a')
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "insert into approval_hosts (host, credential_hash, enrolled_at) values ('demo', 'synthetic', now() - interval '1 day')"
        )
        conn.execute("update tool_calls set output='later-result-secret' where source_call_id='call-a'")
        snapshot = {
            'request_id': request_hash,
            'session_id': 'codex-session',
            'turn_id': 'codex-turn-0',
            'cwd': '/synthetic/repo/nested',
            'command': 'pwd',
            'tool': 'Bash',
            'project': '/synthetic/repo',
            'git_common_dir': '/synthetic/repo/.git',
            'git_remote': 'github.com/synthetic/repo',
        }
        event_row = conn.execute(
            'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
            "values ('demo', 'approval', %s, %s, 'synthetic') returning id",
            (request_hash, Jsonb(snapshot)),
        ).fetchone()
        assert event_row is not None
        case_row = conn.execute(
            "insert into decision_cases (event_id, kind) values (%s, 'approval') returning id", (event_row[0],)
        ).fetchone()
        assert case_row is not None
        conn.execute(
            "insert into decision_predictions (case_id, route, model) values (%s, 'abstain', 'synthetic-reviewer')",
            (case_row[0],),
        )
        for event in events:
            event.update(
                session_id='codex-session',
                turn_id='codex-turn-0',
                cwd='/synthetic/repo/nested',
                command='pwd',
                project='/synthetic/repo',
                git_common_dir='/synthetic/repo/.git',
                git_remote='github.com/synthetic/repo',
            )
            if event['kind'] == 'permission_request':
                event['event_id'] = request_hash
            conn.execute(
                'insert into approval_click_events '
                '(namespace, host, kind, event_id, occurred_at, payload, source_proven) '
                "values ('live','demo',%s,%s,%s,%s,true)",
                (event['kind'], event['event_id'], event['time'], Jsonb(event)),
            )
    assert cli.main(['lab', 'collect', '--dry-run']) == 0
    preview = capsys.readouterr().out
    assert cli.main(['lab', 'collect']) == 0
    first = capsys.readouterr().out
    assert preview == first
    assert '3' in first
    assert cli.main(['lab', 'collect']) == 0
    second = capsys.readouterr().out
    assert 'new: 0' in second.lower()
    with db.connect(cli_env.url) as conn:
        rows = conn.execute('select id from practice_cases order by id').fetchall()
    assert len(rows) == 3
    text = ''
    shown = []
    for row in rows:
        assert cli.main(['lab', 'show', str(row[0])]) == 0
        rendered = capsys.readouterr().out
        shown.append(rendered)
        text += rendered
    unmatched = next(item for item in shown if 'ls' in item)
    assert 'pwd' in unmatched
    assert 'later-result-secret' not in unmatched
    assert 'unknown' in unmatched.lower()
    assert 'call-b' in unmatched
    matched = next(item for item in shown if 'call-a' in item and 'call-b' not in item)
    assert request_hash in matched
    assert 'synthetic-reviewer' in matched
    assert '"project": "/synthetic/repo"' in matched
    assert '"cwd": "/synthetic/repo/nested"' in matched
    assert '"branch": "unknown"' in matched
    assert '"reported_decision"' in matched and '"approved"' in matched
    assert '"prediction"' in matched and '"abstain"' in matched
    print(first, second, text, sep='\n')


def test_dry_run_rerun_and_changed_input(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    assert cli.main(['lab', 'collect', '--dry-run']) == 0
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)
    assert cli.main(['lab', 'collect']) == 0
    with db.connect(cli_env.url) as conn:
        before = conn.execute('select id from practice_cases order by id').fetchall()
        conn.execute("update tool_calls set input=%s where source_call_id='call-b'", (Jsonb({'cmd': 'changed'}),))
    capsys.readouterr()
    assert cli.main(['lab', 'collect']) == 0
    output = capsys.readouterr().out.lower()
    assert 'conflict' in output
    with db.connect(cli_env.url) as conn:
        conflicted = conn.execute("select id from practice_cases where native_id='call-b'").fetchone()
        assert conflicted is not None
        assert conflicted[0] in output
        assert conn.execute('select id from practice_cases order by id').fetchall() == before
    for row in before:
        assert cli.main(['lab', 'show', str(row[0])]) == 0
    text = capsys.readouterr().out
    assert 'ls' in text
    assert 'changed' not in text


def test_unsupported_and_malformed_do_not_become_cases(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        row = conn.execute("select turn_id, file_version_id from tool_calls where source_call_id='call-c'").fetchone()
        assert row is not None
        for call_id, name, args in [('bad', 'Bash', {}), ('nonshell', 'Read', {'file_path': '/demo'})]:
            conn.execute(
                'insert into tool_calls (turn_id, source, source_call_id, name, input, file_version_id) '
                "values (%s,'claude',%s,%s,%s,%s)",
                (row[0], call_id, name, Jsonb(args), row[1]),
            )
    assert cli.main(['lab', 'collect']) == 0
    output = capsys.readouterr().out.lower()
    assert 'unsupported' in output
    assert 'unresolved' in output
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (3,)


def test_reparse_keeps_native_identity(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    assert cli.main(['lab', 'collect']) == 0
    with db.connect(cli_env.url) as conn:
        first = conn.execute('select id from practice_cases order by id').fetchall()
        row = conn.execute(
            'select c.turn_id, c.source, c.source_call_id, c.name, c.input, c.file_version_id '
            "from tool_calls c where c.source_call_id='call-b'"
        ).fetchone()
        assert row is not None
        conn.execute("delete from tool_calls where source_call_id='call-b'")
        conn.execute(
            'insert into tool_calls (turn_id, source, source_call_id, name, input, file_version_id) '
            'values (%s,%s,%s,%s,%s,%s)',
            (*row[:4], Jsonb(row[4]), row[5]),
        )
    assert cli.main(['lab', 'collect']) == 0
    output = capsys.readouterr().out.lower()
    assert 'duplicate' in output
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select id from practice_cases order by id').fetchall() == first


def test_existing_parser_fixtures(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    import json
    from pathlib import Path

    from tests.parsers.test_codex import FIXTURES as CODEX_FIXTURES
    from tests.parsers.test_codex import NEW
    from tests.parsers.test_pi import DEMO
    from tests.parsers.test_pi import FIXTURES as PI_FIXTURES
    from tests.test_land import ingest, write

    fixtures = Path(__file__).parent / 'fixtures'
    claude = '-tmp-demo/demo-session-1.jsonl'
    write(cli_env, 'demo/claude/' + claude, (fixtures / 'claude' / claude).read_text())
    write(cli_env, 'demo/pi/' + DEMO, (PI_FIXTURES / DEMO).read_text())
    entries = [json.loads(line) for line in (CODEX_FIXTURES / NEW).read_text().splitlines()]
    for entry in entries:
        payload = entry.get('payload', {})
        if payload.get('name') == 'shell':
            payload['name'] = 'exec_command'
            payload['arguments'] = json.dumps({'cmd': ' '.join(json.loads(payload['arguments'])['command'])})
    write(cli_env, 'demo/codex/' + NEW, ''.join(json.dumps(entry) + '\n' for entry in entries))
    assert ingest(cli_env) == 0
    capsys.readouterr()
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        ids = conn.execute('select id from practice_cases order by id').fetchall()
    shown = []
    for row in ids:
        assert cli.main(['lab', 'show', str(row[0])]) == 0
        shown.append(capsys.readouterr().out)
    text = '\n'.join(shown)
    for expected in ('toolu_ok', 'call_demo_1', 'new-call-1', 'make deploy'):
        assert expected in text


@pytest.mark.parametrize(
    'variant', ['missing_call', 'conflict', 'ambiguous', 'wrong_enrollment', 'unmatched', 'absent_result', 'cross_turn']
)
def test_uncertain_report_stays_unmatched(cli_env: CliEnv, capsys: pytest.CaptureFixture[str], variant: str) -> None:
    from psycopg.types.json import Jsonb

    from tests.test_cr_clicks import triple

    seed_calls(cli_env)
    request_hash = hashlib.sha256(b'second-request').hexdigest()
    events = triple('call-a')
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "insert into approval_hosts (host, credential_hash, enrolled_at) values ('demo', 'synthetic', now() - interval '1 day')"
        )
        if variant == 'wrong_enrollment':
            conn.execute("update approval_hosts set enrolled_at = now() + interval '1 day'")
        snapshot = {
            'request_id': request_hash,
            'session_id': 'codex-session',
            'turn_id': 'native-turn',
            'cwd': '/synthetic/repo/nested',
            'command': 'pwd',
            'tool': 'Bash',
        }
        conn.execute(
            'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
            "values ('demo','approval',%s,%s,'fixture')",
            (request_hash, Jsonb(snapshot)),
        )
        if variant == 'missing_call':
            conn.execute("delete from tool_calls where source_call_id='call-a'")
        if variant == 'ambiguous':
            conn.execute("update tool_calls set input=%s where source_call_id='call-b'", (Jsonb({'cmd': 'pwd'}),))
        if variant == 'cross_turn':
            rival = dict(
                events[0],
                session_id='codex-session',
                turn_id='other-turn',
                cwd='/synthetic/repo/nested',
                command='pwd',
                event_id='rival',
            )
            conn.execute(
                'insert into approval_click_events (namespace,host,kind,event_id,occurred_at,payload,source_proven,conflicted) '
                "values ('live','demo',%s,%s,%s,%s,true,true)",
                (rival['kind'], rival['event_id'], rival['time'], Jsonb(rival)),
            )
        for event in events:
            if variant == 'absent_result' and event['kind'] == 'tool_decision':
                continue
            event.update(session_id='codex-session', turn_id='native-turn', cwd='/synthetic/repo/nested', command='pwd')
            if event['kind'] == 'permission_request':
                event['event_id'] = request_hash if variant != 'unmatched' else 'different-hash'
            if event['kind'] == 'tool_decision' and variant == 'conflict':
                event['command'] = 'different command'
            conn.execute(
                'insert into approval_click_events '
                '(namespace,host,kind,event_id,occurred_at,payload,source_proven) '
                "values ('live','demo',%s,%s,%s,%s,true)",
                (event['kind'], event['event_id'], event['time'], Jsonb(event)),
            )
    assert cli.main(['lab', 'collect', '--dry-run']) == 0
    preview = capsys.readouterr().out
    assert cli.main(['lab', 'collect']) == 0
    output = capsys.readouterr().out
    assert output == preview
    assert 'unresolved' in output.lower()
    expected_unmatched = 0 if variant == 'absent_result' else 1
    assert f'unmatched_reports: {expected_unmatched}' in output
    with db.connect(cli_env.url) as conn:
        ids = conn.execute('select id from practice_cases').fetchall()
    for row in ids:
        assert cli.main(['lab', 'show', str(row[0])]) == 0
        shown = capsys.readouterr().out
        if 'call-a' in shown:
            assert 'unknown' in shown.lower()
            if variant == 'absent_result':
                assert request_hash in shown
                assert '"reported_decision": "unknown"' in shown
            else:
                assert request_hash not in shown


def test_dry_run_matches_saved_counts_and_ids(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed_calls(cli_env)
    assert cli.main(['lab', 'collect', '--dry-run']) == 0
    preview = capsys.readouterr().out
    with db.connect(cli_env.url) as conn:
        assert conn.execute('select count(*) from practice_cases').fetchone() == (0,)
    assert cli.main(['lab', 'collect']) == 0
    assert capsys.readouterr().out == preview


def test_context_excludes_concurrent_later_and_other_folder(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        row = conn.execute(
            'select c.turn_id, c.file_version_id, t.session_id from tool_calls c '
            "join turns t on t.id=c.turn_id where c.source_call_id='call-b'"
        ).fetchone()
        assert row is not None
        turn_id, file_id, session_id = row
        conn.execute(
            'insert into tool_calls (turn_id,source,source_call_id,name,input,file_version_id) '
            "values (%s,'codex','concurrent','exec_command',%s,%s)",
            (turn_id, Jsonb({'cmd': 'concurrent-secret', 'workdir': '/synthetic/repo/nested'}), file_id),
        )
        for seq, command, cwd in [
            (0, 'other-project-secret', '/synthetic/other'),
            (3, 'later-secret', '/synthetic/repo/nested'),
        ]:
            turn = conn.execute(
                'insert into turns (session_id,source,source_turn_id,seq,role,file_version_id) '
                "values (%s,'codex',%s,%s,'assistant',%s) returning id",
                (session_id, command, seq, file_id),
            ).fetchone()
            assert turn is not None
            conn.execute(
                'insert into tool_calls (turn_id,source,source_call_id,name,input,file_version_id) '
                "values (%s,'codex',%s,'exec_command',%s,%s)",
                (turn[0], command, Jsonb({'cmd': command, 'workdir': cwd}), file_id),
            )
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute("select id from practice_cases where native_id='call-b'").fetchone()
    assert row is not None
    assert cli.main(['lab', 'show', row[0]]) == 0
    text = capsys.readouterr().out
    assert 'pwd' in text
    assert all(secret not in text for secret in ('concurrent-secret', 'other-project-secret', 'later-secret'))


def test_same_command_on_two_hosts_keeps_separate_outcomes(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        file_id = conn.execute(
            'insert into file_versions (host,source,rel_path,sha256) '
            "values ('other','pi','fixture','synthetic') returning id"
        ).fetchone()
        assert file_id is not None
        session = conn.execute(
            'insert into sessions (host,source,source_session_id,file_version_id) '
            "values ('other','pi','pi-session',%s) returning id",
            (file_id[0],),
        ).fetchone()
        assert session is not None
        turn = conn.execute(
            'insert into turns (session_id,source,source_turn_id,seq,role,file_version_id) '
            "values (%s,'pi','pi-turn',0,'assistant',%s) returning id",
            (session[0], file_id[0]),
        ).fetchone()
        assert turn is not None
        conn.execute(
            'insert into tool_calls (turn_id,source,source_call_id,name,input,outcome,file_version_id) '
            "values (%s,'pi','pi-call','bash',%s,'denied',%s)",
            (turn[0], Jsonb({'command': 'ls'}), file_id[0]),
        )
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        rows = conn.execute("select host, id from practice_cases where native_id in ('call-b','pi-call')").fetchall()
    assert {host for host, _ in rows} == {'demo', 'other'}
    shown = {}
    for host, case_id in rows:
        assert cli.main(['lab', 'show', case_id]) == 0
        shown[host] = capsys.readouterr().out
    assert 'denied' in shown['other']
    assert 'unknown' in shown['demo']


def test_show_escapes_terminal_controls(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute(
            "update tool_calls set input=%s where source_call_id='call-b'",
            (Jsonb({'cmd': 'demo\x1b]0;title\x07\x7f'}),),
        )
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute("select id from practice_cases where native_id='call-b'").fetchone()
    assert row is not None
    assert cli.main(['lab', 'show', row[0]]) == 0
    result = capsys.readouterr().out
    assert '\x1b' not in result and '\x07' not in result and '\x7f' not in result
    assert '\\u001b' in result and '\\u007f' in result


def test_later_outcome_is_kept_without_replacing_prior_evidence(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    seed_calls(cli_env)
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        conn.execute("update tool_calls set outcome='error', output='synthetic failure' where source_call_id='call-b'")
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute("select id from practice_cases where native_id='call-b'").fetchone()
    assert row is not None
    assert cli.main(['lab', 'show', row[0]]) == 0
    shown = capsys.readouterr().out
    assert 'synthetic failure' in shown
    assert 'unknown' in shown


def test_collect_escapes_untrusted_source_names(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update sessions set source=%s where source='claude'", ('source\x1b]0;demo\x07\x7f',))
    assert cli.main(['lab', 'collect']) == 0
    shown = capsys.readouterr().out
    assert '\x1b' not in shown and '\x07' not in shown and '\x7f' not in shown


@pytest.mark.parametrize('folder', ['relative', '/synthetic/repo/../other', '/synthetic//repo'])
def test_unproven_folder_does_not_supply_previous_context(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str], folder: str
) -> None:
    from psycopg.types.json import Jsonb

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        for call_id, command in (('call-a', 'pwd'), ('call-b', 'ls')):
            conn.execute(
                'update tool_calls set input=%s where source_call_id=%s',
                (Jsonb({'cmd': command, 'workdir': folder}), call_id),
            )
    assert cli.main(['lab', 'collect']) == 0
    capsys.readouterr()
    with db.connect(cli_env.url) as conn:
        row = conn.execute("select id from practice_cases where native_id='call-b'").fetchone()
    assert row is not None
    assert cli.main(['lab', 'show', row[0]]) == 0
    assert 'pwd' not in capsys.readouterr().out


def test_reattributed_session_is_unresolved(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update sessions set host='other' where source='codex'")
    assert cli.main(['lab', 'collect']) == 0
    output = capsys.readouterr().out
    assert 'unresolved: 2' in output
    with db.connect(cli_env.url) as conn:
        assert conn.execute("select count(*) from practice_cases where source='codex'").fetchone() == (0,)
