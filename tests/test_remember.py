"""Filing the remember queue: `remember.file`, `remember.waiting`, `lessons.remember_merge`, and the dream run's use of them."""

from collections.abc import Iterator
from typing import Any

import psycopg
import pytest

from brain_dongle import dream, embed, lessons, llm, remember
from tests.fakeembed import FakeEmbed
from tests.test_dream import Env, build, go
from tests.test_lessons import (
    EMBED_MODEL,
    events,
    evidence,
    lesson_rows,
    merge,
    mk_lesson,
    seed_evidence,
    snapshot,
)
from tests.test_reflect import seed

TEXT = 'Always run make check before you push.'
RULE = 'Run make check before every push.'


def said(
    lesson: str = RULE,
    kind: str = 'workflow',
    scope: tuple[str, str | None] = ('global', None),
) -> dict[str, Any]:
    return {'lesson': lesson, 'kind': kind, 'scope_type': scope[0], 'scope_value': scope[1]}


@pytest.fixture
def env(db: psycopg.Connection) -> Iterator[Env]:
    e = build(db, replies={'remember': said()})
    yield e
    e.stop()


def queue(
    db: psycopg.Connection,
    text: str = TEXT,
    scope: tuple[str, str | None] | None = None,
    repo: str | None = None,
) -> int:
    row = db.execute(
        'insert into remembered (text, scope_type, scope_value, repo) values (%s, %s, %s, %s) returning id',
        (text, scope[0] if scope else None, scope[1] if scope else None, repo),
    ).fetchone()
    assert row is not None
    return int(row[0])


def file(env: Env, row_id: int) -> str:
    return remember.file(env.db, env.chat, env.embedder, EMBED_MODEL, row_id)


def row_state(db: psycopg.Connection, row_id: int) -> tuple[Any, ...]:
    row = db.execute(
        'select filed_at is not null, lesson_id, error from remembered where id = %s', (row_id,)
    ).fetchone()
    assert row is not None
    return tuple(row)


def names(env: Env) -> list[str]:
    return env.llm.names()


def test_a_waiting_row_with_no_near_lessons_becomes_a_new_candidate(env: Env) -> None:
    rid = queue(env.db)
    assert file(env, rid) == 'new #1'
    assert lesson_rows(env.db) == [(1, 'workflow', RULE, 'global', None, 'candidate', False, None)]
    assert events(env.db, 1) == [('new', None, f'remember #{rid}')]
    assert evidence(env.db, 1) == []
    assert row_state(env.db, rid) == (True, 1, None)
    assert names(env) == ['remember']
    assert remember.waiting(env.db) == []


def test_the_prompt_carries_the_text_and_the_repo(env: Env) -> None:
    rid = queue(env.db, 'Say <remember>hi</remember> now', repo='web')
    file(env, rid)
    (request,) = env.llm.requests
    body = '\n'.join(m['content'] for m in request['messages'])
    assert 'Say &lt;remember>hi' in body
    assert 'web' in body
    assert request['response_format']['json_schema']['name'] == 'remember'
    assert remember.REMEMBER_SCHEMA['required'] == ['lesson', 'kind', 'scope_type', 'scope_value']


def test_none_is_the_repo_when_the_row_has_none(env: Env) -> None:
    file(env, queue(env.db))
    body = '\n'.join(m['content'] for m in env.llm.requests[0]['messages'])
    assert 'none' in body


@pytest.mark.parametrize(
    ('stated', 'model'),
    [(('global', None), ('repo', 'x')), (('repo', 'x'), ('global', None)), (('org', 'acme'), ('repo', None))],
)
def test_a_stated_scope_overrides_the_models(
    env: Env, stated: tuple[str, str | None], model: tuple[str, str | None]
) -> None:
    env.llm.replies['remember'] = said(scope=model)
    file(env, queue(env.db, scope=stated))
    assert lesson_rows(env.db)[0][3:5] == stated


def test_a_model_repo_scope_with_no_value_takes_the_rows_repo(env: Env) -> None:
    env.llm.replies['remember'] = said(scope=('repo', None))
    file(env, queue(env.db, repo='web'))
    assert lesson_rows(env.db)[0][3:5] == ('repo', 'web')


def test_a_model_repo_scope_with_no_value_and_no_repo_is_a_bad_reply(env: Env) -> None:
    env.llm.replies['remember'] = said(scope=('repo', None))
    rid = queue(env.db)
    assert file(env, rid).startswith('error ')
    assert row_state(env.db, rid)[:2] == (False, None)
    assert row_state(env.db, rid)[2]
    assert lesson_rows(env.db) == []


def test_a_bad_kind_is_a_bad_reply(env: Env) -> None:
    env.llm.replies['remember'] = said(kind='nonsense')
    rid = queue(env.db)
    assert file(env, rid).startswith('error ')
    assert row_state(env.db, rid)[:2] == (False, None)


def test_a_long_rule_is_cut_like_a_reflected_one(env: Env) -> None:
    env.llm.replies['remember'] = said(lesson='x' * 500)
    file(env, queue(env.db))
    assert len(lesson_rows(env.db)[0][2]) == 300


def reinforcing(env: Env, **kw: Any) -> int:
    lid = mk_lesson(env.db, RULE, **kw)
    env.llm.replies['merge'] = merge('reinforce', lid)
    return lid


def test_reinforce_of_a_live_lesson_adds_an_event_only(env: Env) -> None:
    lid = reinforcing(env, status='live')
    rid = queue(env.db)
    assert file(env, rid) == f'reinforce #{lid}'
    assert len(lesson_rows(env.db)) == 1
    assert lesson_rows(env.db)[0][5] == 'live'
    assert events(env.db, lid) == [('reinforce', None, f'remember #{rid}')]
    assert evidence(env.db, lid) == []
    assert row_state(env.db, rid) == (True, lid, None)


def test_reinforce_never_promotes_a_candidate(env: Env) -> None:
    a, b = seed(env.db, ['one', 'two'])
    lid = reinforcing(env, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'support')])
    file(env, queue(env.db))
    assert lesson_rows(env.db)[0][5] == 'candidate'
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']
    assert len(evidence(env.db, lid)) == 2


@pytest.mark.parametrize(
    'kw',
    [
        {'status': 'killed'},
        {'status': 'replaced'},
        {'status': 'candidate', 'edited': True},
        {'status': 'live', 'edited': True},
    ],
)
def test_reinforce_keeps_a_guarded_lessons_status(env: Env, kw: dict[str, Any]) -> None:
    lid = reinforcing(env, **kw)
    before = lesson_rows(env.db)
    rid = queue(env.db)
    assert file(env, rid) == f'reinforce #{lid}'
    assert lesson_rows(env.db) == before
    assert events(env.db, lid) == [('reinforce', None, f'remember #{rid}')]


@pytest.mark.parametrize('action', ['narrow', 'replace'])
def test_narrow_and_replace_add_a_new_candidate_and_leave_the_old_one(env: Env, action: str) -> None:
    lid = mk_lesson(env.db, 'Use the cache.', kind='fact', status='live')
    env.llm.replies['merge'] = merge(action, lid, ('repo', 'demo') if action == 'narrow' else None)
    env.llm.replies['remember'] = said(kind='fact')
    before = lesson_rows(env.db)[0]
    rid = queue(env.db)
    assert file(env, rid) == 'new #2'
    old, new = lesson_rows(env.db)
    assert old == before
    assert new[5] == 'candidate'
    assert new[7] is None
    assert events(env.db, lid) == []
    assert events(env.db, 2) == [('new', None, f'remember #{rid}')]


def test_a_new_with_near_lessons_is_a_candidate(env: Env) -> None:
    mk_lesson(env.db, 'Use the cache.')
    env.llm.replies['merge'] = merge('new')
    assert file(env, queue(env.db)) == 'new #2'
    assert names(env) == ['remember', 'merge']
    merge_text = '\n'.join(m['content'] for m in env.llm.requests[1]['messages'])
    assert 'Ryan asked an agent to remember this.' in merge_text


def test_a_bad_reply_sets_error_and_a_second_gives_up(env: Env) -> None:
    env.llm.cut_when = TEXT
    rid = queue(env.db)
    assert file(env, rid).startswith('error ')
    assert row_state(env.db, rid) == (False, None, 'bad response: cut off')
    assert remember.waiting(env.db) == [rid]
    assert file(env, rid).startswith('error ')
    assert row_state(env.db, rid) == (False, None, 'gave up: bad response: cut off')
    assert remember.waiting(env.db) == []
    assert lesson_rows(env.db) == []


def test_a_good_second_try_clears_the_error(env: Env) -> None:
    env.llm.cut_when = TEXT
    rid = queue(env.db)
    file(env, rid)
    env.llm.cut_when = None
    assert file(env, rid) == 'new #1'
    assert row_state(env.db, rid) == (True, 1, None)


def test_a_bad_merge_reply_is_a_bad_reply_too(env: Env) -> None:
    mk_lesson(env.db, 'Use the cache.')
    env.llm.cut_when = 'proposed'
    rid = queue(env.db)
    assert file(env, rid).startswith('error ')
    assert row_state(env.db, rid)[:2] == (False, None)
    assert len(lesson_rows(env.db)) == 1


def test_waiting_is_oldest_first_and_skips_filed_and_gave_up(env: Env) -> None:
    a, b, c, d = (queue(env.db, f'text {i}') for i in range(4))
    env.db.execute('update remembered set filed_at = now() where id = %s', (b,))
    env.db.execute("update remembered set error = 'gave up: x' where id = %s", (c,))
    env.db.execute("update remembered set error = 'bad response: cut off' where id = %s", (d,))
    assert remember.waiting(env.db) == [a, d]


def test_an_already_filed_row_is_skipped_without_a_model_call(env: Env) -> None:
    rid = queue(env.db)
    file(env, rid)
    env.llm.requests.clear()
    assert file(env, rid) == 'skipped'
    assert env.llm.requests == []
    assert len(lesson_rows(env.db)) == 1


def test_a_row_filed_during_the_model_call_is_skipped_and_writes_nothing(env: Env) -> None:
    rid = queue(env.db)

    class Racing(llm.Chat):
        def complete_json(self, messages: list[dict[str, Any]], name: str, schema: dict[str, Any]) -> dict[str, Any]:
            reply = super().complete_json(messages, name, schema)
            env.db.execute('update remembered set filed_at = now() where id = %s', (rid,))
            return reply

    env.chat = Racing(env.chat.url, env.chat.model)
    before = snapshot(env.db)
    assert file(env, rid) == 'skipped'
    assert snapshot(env.db) == before
    assert lesson_rows(env.db) == []


def test_remember_merge_returns_none_for_a_filed_row(env: Env) -> None:
    rid = queue(env.db)
    env.db.execute('update remembered set filed_at = now() where id = %s', (rid,))
    got = lessons.remember_merge(
        env.db,
        env.chat,
        env.embedder,
        EMBED_MODEL,
        rule=RULE,
        kind='workflow',
        scope_type='global',
        scope_value=None,
        remembered_id=rid,
    )
    assert got is None
    assert lesson_rows(env.db) == []


def test_an_embed_error_fails_the_run_and_the_row_stays_waiting(db: psycopg.Connection) -> None:
    e = build(db, replies={'remember': said()})
    e.emb.stop()
    e.emb = FakeEmbed(mode='500').start()
    e.embedder = embed.Embedder(e.emb.url, EMBED_MODEL)
    try:
        rid = queue(db)
        with pytest.raises(dream.DreamFailed) as caught:
            go(e)
        assert 'HTTP 500' in str(caught.value)
        assert caught.value.result.remembered_filed == 0
        assert row_state(db, rid) == (False, None, None)
        assert remember.waiting(db) == [rid]
        assert lesson_rows(db) == []
    finally:
        e.stop()


def test_a_gave_up_row_is_skipped_without_a_model_call(env: Env) -> None:
    rid = queue(env.db)
    env.db.execute("update remembered set error = 'gave up: bad response: cut off' where id = %s", (rid,))
    assert file(env, rid) == 'skipped'
    assert env.llm.requests == []
    assert row_state(env.db, rid) == (False, None, 'gave up: bad response: cut off')
