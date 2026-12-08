import threading
import time
from collections.abc import Iterator
from typing import Any, LiteralString

import psycopg
import pytest

from brain_dongle import cli, embed, lessons, llm
from tests.conftest import CliEnv, schema_url
from tests.fakeembed import FakeEmbed
from tests.fakellm import FakeLLM
from tests.test_lessons import (
    EMBED_MODEL,
    SCREEN,
    Env,
    configure,
    events,
    evidence,
    lesson_rows,
    merge,
    mk_lesson,
    run,
    run_apply,
    two,
)
from tests.test_reflect import CORRECTION, MODEL

NEW_RULE = 'Use an index, not a cache.'
OLD_RULE = 'Prefer an index to a cache.'


@pytest.fixture
def env(db: psycopg.Connection) -> Iterator[Env]:
    fake = FakeLLM(replies={'screen': SCREEN, 'lesson': CORRECTION}).start()
    emb = FakeEmbed().start()
    yield Env(db, fake, emb, llm.Chat(fake.url, MODEL), embed.Embedder(emb.url, EMBED_MODEL))
    fake.stop()
    emb.stop()


def row(db: psycopg.Connection, lesson_id: int = 1) -> tuple[Any, ...]:
    found = db.execute(
        'select kind, rule, scope_type, scope_value, status, human_edited, embed_sha256 from lessons where id = %s',
        (lesson_id,),
    ).fetchone()
    assert found is not None
    return found


def one(db: psycopg.Connection, status: str = 'candidate', **kw: Any) -> int:
    return mk_lesson(db, OLD_RULE, status=status, **kw)


def test_edit_rule_marks_it_edited_and_clears_the_embed_hash(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db)
    db.execute("update lessons set embed_sha256 = 'abc' where id = 1")
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--rule', NEW_RULE)
    assert (code, out.strip()) == (0, 'edited #1: rule')
    kind, rule, _st, _sv, status, edited, sha = row(db)
    assert (rule, edited, sha, status, kind) == (NEW_RULE, True, None, 'candidate', 'behavior')
    assert events(db, 1) == [('edit', None, 'rule')]


def test_edit_scope_and_kind_lists_sorted_fields(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db)
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--scope', 'repo:demo', '--kind', 'preference')
    assert (code, out.strip()) == (0, 'edited #1: kind, scope')
    assert row(db)[:4] == ('preference', OLD_RULE, 'repo', 'demo')
    assert events(db, 1) == [('edit', None, 'kind, scope')]


def test_edit_detail_is_sorted_not_signature_order(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db)
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--rule', 'X', '--kind', 'fact', '--status', 'live')
    assert (code, out.strip()) == (0, 'edited #1: kind, rule, status')
    assert events(db, 1) == [('edit', None, 'kind, rule, status')]


def test_a_status_only_edit_sets_human_edited(db: psycopg.Connection) -> None:
    one(db)
    assert lessons.edit(db, 1, status='live') == ['status']
    assert row(db)[4:6] == ('live', True)


def test_an_edit_with_the_same_values_is_unchanged(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db)
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--rule', OLD_RULE, '--kind', 'behavior', '--scope', 'global')
    assert (code, out.strip()) == (0, '#1 unchanged')
    assert events(db, 1) == []
    assert row(db)[5] is False
    assert lessons.edit(db, 1, status='candidate') == []


@pytest.mark.parametrize(
    'argv',
    [
        ['--scope', 'repo'],
        ['--scope', 'repo:'],
        ['--scope', 'repo:  '],
        ['--scope', 'global:x'],
        ['--scope', 'planet:x'],
        ['--kind', 'rule'],
        ['--status', 'killed'],
        ['--rule', '   '],
        ['--rule', ''],
        [],
    ],
)
def test_bad_edit_arguments_exit_two_and_change_nothing(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], argv: list[str]
) -> None:
    one(db)
    before = row(db)
    try:
        code = cli.main(['lessons', 'edit', '1', *argv])
    except SystemExit as exc:
        code = exc.code
    assert code == 2
    assert row(db) == before
    assert events(db, 1) == []


def test_no_flags_is_checked_before_the_id_lookup(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, 'lessons', 'edit', '999')
    assert code == 2
    assert err.strip() == 'bdongle lessons: nothing to edit'


@pytest.mark.parametrize(
    'change',
    [
        {'scope': ('repo', None)},
        {'scope': ('repo', '  ')},
        {'scope': ('global', 'x')},
        {'scope': ('planet', 'x')},
        {'kind': 'rule'},
        {'status': 'killed'},
        {'rule': '  '},
    ],
)
def test_edit_function_rejects_bad_values(db: psycopg.Connection, change: dict[str, Any]) -> None:
    one(db)
    before = row(db)
    with pytest.raises(ValueError):
        lessons.edit(db, 1, **change)
    assert row(db) == before
    assert events(db, 1) == []


def test_scope_values_are_stored_stripped(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db)
    code, _, _ = run(capsys, 'lessons', 'edit', '1', '--scope', ' repo: demo ')
    assert code == 0
    assert row(db)[2:4] == ('repo', 'demo')
    lessons.edit(db, 1, scope=('org', ' acme '))
    assert row(db)[2:4] == ('org', 'acme')


def test_edit_scope_global_clears_the_value(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db, scope=('repo', 'demo'))
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--scope', 'global')
    assert (code, out.strip()) == (0, 'edited #1: scope')
    assert row(db)[2:4] == ('global', None)


def test_edit_rule_is_allowed_on_killed_and_replaced(db: psycopg.Connection) -> None:
    one(db, 'killed')
    mk_lesson(db, 'Old fact.', kind='fact', status='replaced')
    assert lessons.edit(db, 1, rule='A') == ['rule']
    assert lessons.edit(db, 2, rule='B') == ['rule']
    assert row(db, 1)[4] == 'killed'
    assert row(db, 2)[4] == 'replaced'


def test_edit_status_live_revives_a_killed_lesson(db: psycopg.Connection) -> None:
    one(db, 'killed')
    assert lessons.edit(db, 1, status='live') == ['status']
    assert row(db)[4] == 'live'


def test_edit_status_of_a_replaced_lesson_is_refused(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db, 'replaced')
    before = row(db)
    code, _, err = run(capsys, 'lessons', 'edit', '1', '--status', 'live')
    assert code == 1
    assert 'was replaced' in err
    assert row(db) == before
    with pytest.raises(ValueError, match='lesson 1 was replaced; edit its successor'):
        lessons.edit(db, 1, status='live')
    assert events(db, 1) == []


def test_kill_and_revive(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    one(db)
    code, out, _ = run(capsys, 'lessons', 'kill', '1', '--reason', 'wrong')
    assert (code, out.strip()) == (0, 'killed #1')
    assert row(db)[4:6] == ('killed', False)
    assert events(db, 1) == [('kill', None, 'wrong')]
    code, out, _ = run(capsys, 'lessons', 'kill', '1')
    assert (code, out.strip()) == (0, '#1 was already killed')
    assert events(db, 1) == [('kill', None, 'wrong')]
    code, _, _ = run(capsys, 'lessons', 'edit', '1', '--status', 'live')
    assert code == 0
    assert row(db)[4] == 'live'


def test_kill_without_a_reason_writes_a_null_detail(db: psycopg.Connection) -> None:
    one(db)
    assert lessons.kill(db, 1) == 'killed'
    assert events(db, 1) == [('kill', None, None)]
    assert lessons.kill(db, 1) == 'already killed'


def test_kill_refuses_a_replaced_lesson(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    one(db, 'replaced')
    assert lessons.kill(db, 1) == 'replaced'
    code, out, _ = run(capsys, 'lessons', 'kill', '1')
    assert (code, out.strip()) == (0, '#1 was replaced')
    assert row(db)[4] == 'replaced'
    assert events(db, 1) == []


def test_missing_ids(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, 'lessons', 'edit', '999', '--rule', 'x')
    assert (code, err.strip()) == (1, 'bdongle lessons: no lesson 999')
    code, _, err = run(capsys, 'lessons', 'kill', '999')
    assert (code, err.strip()) == (1, 'bdongle lessons: no lesson 999')
    with pytest.raises(lessons.LessonNotFound):
        lessons.edit(db, 999, rule='x')
    with pytest.raises(lessons.LessonNotFound):
        lessons.kill(db, 999)


def _held(test_schema: str, work: Any, change: LiteralString) -> tuple[Any, bool]:
    """Run `work()` in a thread while another connection holds lesson 1; that connection then commits `change`."""
    other = psycopg.connect(schema_url(test_schema))
    out: list[Any] = []

    def target() -> None:
        try:
            out.append(work())
        except ValueError as exc:
            out.append(exc)

    try:
        other.execute('select id from lessons where id = 1 for update')
        thread = threading.Thread(target=target)
        thread.start()
        time.sleep(1)
        waiting = not out
        other.execute(change)
        other.commit()
    finally:
        other.close()
    thread.join(timeout=30)
    return out[0], waiting


def test_kill_waits_for_the_row_lock_and_sees_the_new_status(db: psycopg.Connection, test_schema: str) -> None:
    one(db)
    result, waited = _held(test_schema, lambda: lessons.kill(db, 1), "update lessons set status = 'killed'")
    assert waited
    assert result == 'already killed'
    assert events(db, 1) == []


def test_kill_does_not_kill_a_lesson_replaced_meanwhile(db: psycopg.Connection, test_schema: str) -> None:
    one(db)
    result, waited = _held(test_schema, lambda: lessons.kill(db, 1), "update lessons set status = 'replaced'")
    assert waited
    assert result == 'replaced'
    assert row(db)[4] == 'replaced'


def test_edit_waits_for_the_row_lock_and_sees_the_new_status(db: psycopg.Connection, test_schema: str) -> None:
    one(db)
    result, waited = _held(
        test_schema, lambda: lessons.edit(db, 1, status='live'), "update lessons set status = 'replaced'"
    )
    assert waited
    assert isinstance(result, ValueError)
    assert row(db)[4] == 'replaced'


def test_a_hand_edit_survives_a_narrow_and_is_re_embedded(env: Env) -> None:
    _a, _b, rb = two(env, 'Use a cache.')
    lid = mk_lesson(env.db, OLD_RULE, status='live')
    lessons.edit(env.db, lid, rule=NEW_RULE)
    assert row(env.db, lid)[6] is None
    sha = embed.text_sha256(NEW_RULE)
    assert env.db.execute('select count(*) from embeddings where text_sha256 = %s', (sha,)).fetchone() == (0,)
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    applied = run_apply(env, rb)
    assert env.db.execute(
        'select count(*) from embeddings where text_sha256 = %s and model = %s', (sha, EMBED_MODEL)
    ).fetchone() == (1,)
    assert row(env.db, lid)[6] == sha
    old, new = lesson_rows(env.db)
    assert old[2:5] == (NEW_RULE, 'global', None)
    assert old[6] is True
    assert applied == lessons.Applied('new', new[0], 'candidate')
    assert evidence(env.db, lid) == []


def test_a_killed_lesson_stays_killed_when_reinforced(env: Env) -> None:
    _a, b, rb = two(env)
    lid = mk_lesson(env.db, OLD_RULE, status='candidate')
    lessons.kill(env.db, lid, 'no')
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, rb)
    assert row(env.db, lid)[4] == 'killed'
    assert evidence(env.db, lid) == [(b, 'support')]


def test_edit_show_kill_list_as_in_try_it(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    configure(cli_env, env.llm, env.emb)
    one(db)
    code, out, _ = run(capsys, 'lessons', 'edit', '1', '--rule', NEW_RULE, '--scope', 'repo:demo')
    assert (code, out.strip()) == (0, 'edited #1: rule, scope')
    _, out, _ = run(capsys, 'lessons', 'show', '1')
    assert 'edited by hand' in out
    assert ' edit: rule, scope' in out
    run(capsys, 'lessons', 'kill', '1', '--reason', 'too narrow')
    assert run(capsys, 'lessons', 'list')[1] == ''
    assert (
        run(capsys, 'lessons', 'list', '--all')[1].strip()
        == f'#1 killed behavior [repo:demo] {NEW_RULE} (+0/-0, 0 sessions, 0 days, 0 repos)'
    )
