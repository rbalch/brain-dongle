"""Review private snippets without running them or hiding control bytes."""

from psycopg.types.json import Jsonb

from brain_dongle import db, practice_tags
from tests.test_sr_tag import Terminal, seed

SNIPPET = 'const example = "\x1b[2J"\n' + '// context\n' * 16 + 'await tools.exec_command(args)'


def prepare(cli_env):
    seed(cli_env)
    with db.connect(cli_env.url) as conn:
        evidence = {
            'kind': 'wrapper',
            'input': {'wrapper': SNIPPET, 'time': '10:05:40', 'tool': 'functions.exec'},
            'scope': {'branch': 'topic', 'session_cwd': '/demo/widget'},
        }
        conn.execute(
            """insert into practice_cases(id,origin,host,source,native_session,native_id,evidence,fingerprint,created_at)
            values ('code','archive','laptop','codex','other','wrapper',%s,'fixture',now()-interval '1 day')""",
            (Jsonb(evidence),),
        )


def test_varied_five_preserve_kinds_hosts_and_resume(cli_env):
    prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        recent = practice_tags.Batch(conn, resume=False, limit=5, sample='recent')
        assert 'code' not in recent.ids
        batch = practice_tags.Batch(conn, resume=False, limit=5)
        assert len(batch.ids) == 5 and 'code' in batch.ids
        index = batch.ids.index('code')
        batch.save(index, 0, 'whole request', index)
        resumed = practice_tags.Batch(conn, resume=True, limit=5)
        assert resumed.ids == batch.ids and resumed.position == index
        assert resumed.undo() == (index, None, None)
        assert conn.execute('select count(*) from decision_labels').fetchone() == (0,)


def test_wrapper_in_terminal(cli_env):
    prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update practice_cases set created_at=now() where id='code'")
    term = Terminal(cli_env, '--sample', 'recent')
    try:
        initial = term.read()
        for text in ('Codex wrapper', 'laptop', 'widget', 'topic', '10:05:40', r'\x1b[2J', 'PgDn'):
            assert text in initial
        output = ''.join(term.step(b'\x1b[6~') for _ in range(6))
        assert 'tools.exec_command' in output
        term.step(b'p', 'synthetic-0')
        term.step(b'u', 'Codex wrapper')
        term.step(b'q')
    finally:
        term.close()


def test_feed_labels_wrapper_on_narrow_screen_and_opens_full_review(cli_env):
    from brain_dongle import practice_prompts
    from tests.test_sr_watch import Watch

    prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        conn.execute("update practice_cases set created_at=now() where id='code'")
        practice_prompts.save(conn, 'First', None)
        practice_prompts.save(conn, 'Second', 1)
    feed = Watch(cli_env, width=48)
    try:
        initial = feed.read()
        assert 'Codex wrapper' in initial and '10:05:40' in initial
        feed.step(b'g', 'Only direct')
        feed.step(b'\n', 'Codex wrapper', r'\x1b[2J')
        feed.step(b'\x1b')
        feed.step(b'p')
        feed.step(b'q')
        assert feed.process.wait(timeout=5) == 0
        assert not feed.calls.read_text()
        with db.connect(cli_env.url) as conn:
            assert practice_tags.history(conn, 'code')[0]['answer'] == 'ask'
    finally:
        feed.close()


def test_old_blank_command_cannot_block_recent_or_resume(cli_env):
    import pytest

    prepare(cli_env)
    with db.connect(cli_env.url) as conn:
        original = practice_tags.Batch(conn, resume=False, limit=2, sample='recent')
        conn.execute("update practice_cases set evidence=%s where id='case-0'", (Jsonb({'input': {'command': ' '}}),))
        resumed = practice_tags.Batch(conn, resume=True, limit=2)
        assert resumed.ids == original.ids
        assert 'unsupported' in resumed.review_data({})[0].cases[0].command.lower()
        with pytest.raises(practice_tags.TagError, match='unsupported'):
            resumed.save(0, 0, None, 1)
        resumed.save(0, 2, None, 1)
        assert resumed.position == 1
        assert practice_tags.Batch(conn, resume=False, limit=2, sample='recent').ids == ['case-1', 'case-2']
