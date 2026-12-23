"""Acceptance checks for varied private review batches."""

from psycopg.types.json import Jsonb

from brain_dongle import db, practice_tags
from tests.conftest import CliEnv
from tests.test_sr_tag import Terminal, tags


def seed(env: CliEnv) -> None:
    rows = [
        ('old', 'uv lock --check', 2),
        ('check', 'uv lock --check', 1),
        ('upgrade', 'uv lock --upgrade', 7),
        ('one', 'echo one', 3),
        ('two', 'echo two', 4),
        ('three', 'echo three', 5),
        ('pipe', 'echo x | sort', 6),
    ]
    with db.connect(env.url) as conn:
        for case_id, command, age in rows:
            evidence = {
                'command': command,
                'cwd': '/demo/repo',
                'project': '/demo/repo',
                'tool': 'Bash',
                'codex_version': '0.178.0',
                'session_id': 'session',
                'request_id': case_id,
                'git_common_dir': '/demo/repo/.git',
                'git_remote': 'synthetic/repo',
            }
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint,created_at) '
                "values (%s,'observation','demo','approval','',%s,%s,%s,now()-(%s * interval '1 second'))",
                (case_id, case_id, Jsonb(evidence), case_id, age),
            )


def test_walkthrough(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = Terminal(cli_env, '--limit', '5')
    try:
        text = terminal.read()
        assert 'uv lock --check' in text
        print(text)
        text = terminal.step(b'a', 'uv lock --upgrade')
        print(text)
        for key in (b'p', b'a', b'p', b'a'):
            print(terminal.step(key))
        terminal.step(b'\x1b')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    results = tags(cli_env)
    assert len(results) == 5
    assert {row[0] for row in results}.issuperset({'check', 'upgrade'})
    assert 'old' not in {row[0] for row in results}
    print('Tagged IDs:', [row[0] for row in results])


def test_recent_and_resume(cli_env: CliEnv) -> None:
    seed(cli_env)
    terminal = Terminal(cli_env, '--limit', '5', '--sample', 'recent')
    try:
        assert 'uv lock --check' in terminal.read()
        terminal.step(b'a', 'uv lock --check')
        terminal.step(b'q')
        assert terminal.process.wait(timeout=5) == 0
    finally:
        terminal.close()
    resumed = Terminal(cli_env, '--resume')
    try:
        assert 'uv lock --check' in resumed.read()
        resumed.step(b'q')
        assert resumed.process.wait(timeout=5) == 0
    finally:
        resumed.close()


def test_batch_sizes_and_frozen_ids(cli_env: CliEnv) -> None:
    with db.connect(cli_env.url) as conn:
        assert practice_tags.Batch(conn, resume=False, limit=5).ids == []
    seed(cli_env)
    with db.connect(cli_env.url) as conn:
        single = practice_tags.Batch(conn, resume=False, limit=1)
        assert len(single.ids) == 1
        batch = practice_tags.Batch(conn, resume=False, limit=100)
        assert len(batch.ids) == len(set(batch.ids)) == 6
        assert 'old' not in batch.ids
        saved = list(batch.ids)
        conn.execute(
            'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
            "values ('new','archive','demo','codex','session','new',%s,'new')",
            (Jsonb({'input': {'command': 'echo new'}}),),
        )
        assert practice_tags.Batch(conn, resume=True, limit=1).ids == saved
        assert conn.execute('select count(*) from practice_tags').fetchone() == (0,)


def test_pair_excludes_shell_syntax_and_scope_changes(cli_env: CliEnv) -> None:
    rows = [
        ('pipe-a', 'echo --one | sort', '/demo/repo', 1),
        ('pipe-b', 'echo --two | sort', '/demo/repo', 2),
        ('quote-a', 'echo "--one"', '/demo/repo', 3),
        ('quote-b', 'echo "--two"', '/demo/repo', 4),
        ('folder-a', 'git show --one', '/demo/a', 5),
        ('folder-b', 'git show --two', '/demo/b', 6),
        ('safe-a', 'uv lock --check', '/demo/repo', 7),
        ('safe-b', 'uv lock --upgrade', '/demo/repo', 8),
    ]
    with db.connect(cli_env.url) as conn:
        for case_id, command, cwd, age in rows:
            evidence = {
                'command': command,
                'cwd': cwd,
                'project': '/demo',
                'tool': 'Bash',
                'codex_version': '0.178.0',
                'session_id': 'session',
                'request_id': case_id,
            }
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint,created_at) '
                "values (%s,'observation','demo','approval','',%s,%s,%s,now()-(%s * interval '1 second'))",
                (case_id, case_id, Jsonb(evidence), case_id, age),
            )
        batch = practice_tags.Batch(conn, resume=False, limit=2)
        assert batch.ids == ['safe-a', 'safe-b']


def test_missing_scope_and_changed_folder_remain_distinct(cli_env: CliEnv) -> None:
    rows = [('one', '/demo/a'), ('two', '/demo/b'), ('missing-one', None), ('missing-two', None)]
    with db.connect(cli_env.url) as conn:
        for case_id, cwd in rows:
            evidence = {'command': 'echo same', 'cwd': cwd, 'project': '/demo', 'tool': 'Bash'}
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
                "values (%s,'observation','demo','approval','',%s,%s,%s)",
                (case_id, case_id, Jsonb(evidence), case_id),
            )
        batch = practice_tags.Batch(conn, resume=False, limit=10)
        assert set(batch.ids) == {item[0] for item in rows}


def test_linked_observation_is_not_selected_twice(cli_env: CliEnv) -> None:
    from tests.test_sr_tag import seed as seed_archives
    from tests.test_sr_tag import seed_report

    seed_archives(cli_env)
    seed_report(cli_env)
    with db.connect(cli_env.url) as conn:
        evidence = {
            'request_id': 'synthetic-report-request',
            'session_id': 'session',
            'turn_id': 'turn-0',
            'cwd': '/demo/repo-0',
            'command': 'echo synthetic-0\nprintf line-0\x1b]0;hidden-title\x07',
            'tool': 'Bash',
            'project': 'synthetic-known-repo',
        }
        conn.execute(
            'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
            "values ('observation','observation','demo','approval','','synthetic-report-request',%s,'observation')",
            (Jsonb(evidence),),
        )
        batch = practice_tags.Batch(conn, resume=False, limit=20)
        assert len({'observation', 'case-0'} & set(batch.ids)) == 1


def test_controlled_random_and_tool_host_groups(cli_env: CliEnv, monkeypatch) -> None:
    from brain_dongle import practice_sample

    rows = [
        ('a', 'host-a', 'Bash', 'ok', 1),
        ('b', 'host-a', 'Bash', 'ok', 2),
        ('c', 'host-b', 'Bash', 'denied', 3),
        ('d', 'host-c', 'Bash', 'ok', 4),
    ]
    with db.connect(cli_env.url) as conn:
        for case_id, host, tool, state, age in rows:
            evidence = {'command': f'echo {case_id}', 'tool': tool, 'outcome': {'state': state}}
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint,created_at) '
                "values (%s,'observation',%s,'approval','',%s,%s,%s,now()-(%s * interval '1 second'))",
                (case_id, host, case_id, Jsonb(evidence), case_id, age),
            )
        monkeypatch.setattr(practice_sample.random, 'choice', lambda values: values[-1])
        batch = practice_tags.Batch(conn, resume=False, limit=3)
        assert batch.ids == ['c', 'a', 'd']


def test_selected_pair_marks_only_changed_flag(cli_env: CliEnv, monkeypatch) -> None:
    from brain_dongle import review_menu

    seed(cli_env)
    shown = []
    monkeypatch.setattr(review_menu, 'run_saved', lambda data, **kwargs: shown.append(data))
    with db.connect(cli_env.url) as conn:
        batch = practice_tags.Batch(conn, resume=False, limit=5)
        batch.review({})
    assert shown[0].cases[0].command == 'uv lock --check'
    assert shown[0].cases[1].command == 'uv lock --upgrade'
    assert shown[0].highlights == {1: '--upgrade'}
    assert shown[0].highlight_spans == {1: (8, 17)}


def test_archive_tool_uses_native_identity(cli_env: CliEnv) -> None:
    from brain_dongle import practice_cases, practice_sample
    from tests.test_sr_collect import seed_calls

    seed_calls(cli_env)
    with db.connect(cli_env.url) as conn:
        practice_cases.collect(conn, dry_run=False)
        found = practice_sample.candidates(conn)
    tools = {case.command: case.tool for case in found}
    assert tools['pwd'] == 'exec_command'
    assert tools['ls'] == 'exec_command'
    assert tools['make test'] == 'Bash'


def test_unknown_client_never_marks_related_flag(cli_env: CliEnv, monkeypatch) -> None:
    from brain_dongle import review_menu

    with db.connect(cli_env.url) as conn:
        for case_id, command in [('one', 'uv lock --check'), ('two', 'uv lock --upgrade')]:
            evidence = {'command': command, 'cwd': '/demo', 'project': '/demo', 'tool': 'Bash'}
            conn.execute(
                'insert into practice_cases (id,origin,host,source,native_session,native_id,evidence,fingerprint) '
                "values (%s,'observation','demo','approval','',%s,%s,%s)",
                (case_id, case_id, Jsonb(evidence), case_id),
            )
        shown = []
        monkeypatch.setattr(review_menu, 'run_saved', lambda data, **kwargs: shown.append(data))
        practice_tags.Batch(conn, resume=False, limit=2).review({})
        assert shown[0].highlights == {}


def test_flag_detection_rejects_stdin_and_option_terminator() -> None:
    from brain_dongle.practice_sample import changed_flag

    assert changed_flag('cat - file', 'cat -- file') is None


def test_changed_flag_marks_only_its_span_when_repeated_and_wrapped() -> None:
    from types import SimpleNamespace

    from brain_dongle import review_menu

    class Screen(review_menu.Demo):
        def __init__(self, width: int):
            self.h = 30
            self.index = self.scroll = self.scroll_max = 0
            self.cyan = self.green = self.gold = self.pink = self.mute = 0
            self.notice = ''
            self.answers = {}
            self.calls = []
            case = ('id', '', 'echo --upgrade --upgrade', '', '', '')
            context = SimpleNamespace(history=(), repo='', cwd='', task='', effect='')
            self.data = SimpleNamespace(
                cases=[case], contexts=[context], highlights={0: '--upgrade'}, highlight_spans={0: (15, 24)}
            )
            self.width = width

        def put(self, y, x, text, style=0, limit=None):
            if style & review_menu.c.A_REVERSE:
                self.calls.append((y, x, text))

        def progress(self, x, w, ctx):
            pass

        def actions(self, x, w):
            pass

    wide = Screen(40)
    wide.review(0, wide.width)
    assert wide.calls == [(6, 18, '--upgrade')]
    narrow = Screen(13)
    narrow.data.cases = [('id', '', 'echo --upgradexx --upgradexx', '', '', '')]
    narrow.data.highlight_spans = {0: (17, 28)}
    narrow.review(0, narrow.width)
    assert narrow.calls == [(7, 11, '-'), (8, 3, '-upgradex'), (9, 3, 'x')]
    narrow.calls.clear()
    narrow.h = 18
    narrow.scroll = 2
    narrow.review(0, narrow.width)
    assert narrow.calls == [(6, 3, '-upgradex'), (7, 3, 'x')]
