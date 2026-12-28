import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, LiteralString

import psycopg
import pytest

from brain_dongle import cli, embed, judge, lessons, llm, reflect
from tests.conftest import CliEnv, schema_url
from tests.fakeembed import DIMS, FakeEmbed
from tests.fakellm import FakeLLM
from tests.test_reflect import CORRECTION, MODEL, seed, serve

EMBED_MODEL = 'fake-embed'
RULE = 'Prefer an index to a cache.'
SCREEN = {'signal': 'pushback', 'why': 'rejected the cache'}


@dataclass
class Env:
    db: psycopg.Connection
    llm: FakeLLM
    emb: FakeEmbed
    chat: llm.Chat
    embedder: embed.Embedder


@pytest.fixture
def env(db: psycopg.Connection) -> Iterator[Env]:
    fake = FakeLLM(replies={'screen': SCREEN, 'lesson': CORRECTION}).start()
    emb = FakeEmbed().start()
    yield Env(db, fake, emb, llm.Chat(fake.url, MODEL), embed.Embedder(emb.url, EMBED_MODEL))
    fake.stop()
    emb.stop()


def merge(
    action: str = 'new',
    lesson_id: int | None = None,
    scope: tuple[str, str] | None = None,
    why: str = 'because',
) -> dict[str, Any]:
    return {
        'action': action,
        'lesson_id': lesson_id,
        'new_scope_type': scope[0] if scope else None,
        'new_scope_value': scope[1] if scope else None,
        'why': why,
    }


def refl(
    episode: int,
    rule: str = RULE,
    *,
    signal: str = 'pushback',
    kind: str = 'behavior',
    scope: tuple[str, str | None] = ('global', None),
    why: str = 'user said so',
    correction: bool = True,
) -> reflect.Reflection:
    if not correction:
        return reflect.Reflection(episode, MODEL, reflect.PROMPT_VERSION, 'none', False, None, None, None, None, 'x')
    return reflect.Reflection(episode, MODEL, reflect.PROMPT_VERSION, signal, True, rule, kind, scope[0], scope[1], why)


def mk_lesson(
    db: psycopg.Connection,
    rule: str,
    *,
    kind: str = 'behavior',
    scope: tuple[str, str | None] = ('global', None),
    status: str = 'live',
    edited: bool = False,
) -> int:
    row = db.execute(
        'insert into lessons (kind, rule, scope_type, scope_value, status, human_edited)'
        ' values (%s, %s, %s, %s, %s, %s) returning id',
        (kind, rule, scope[0], scope[1], status, edited),
    ).fetchone()
    assert row is not None
    return row[0]


def lesson_rows(db: psycopg.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        'select id, kind, rule, scope_type, scope_value, status, human_edited, supersedes_id from lessons order by id'
    ).fetchall()


def events(db: psycopg.Connection, lesson_id: int) -> list[tuple[Any, ...]]:
    return db.execute(
        'select action, episode_id, detail from lesson_events where lesson_id = %s order by at, id', (lesson_id,)
    ).fetchall()


def evidence(db: psycopg.Connection, lesson_id: int) -> list[tuple[Any, ...]]:
    return db.execute(
        'select episode_id, stance from lesson_evidence where lesson_id = %s order by episode_id', (lesson_id,)
    ).fetchall()


def snapshot(db: psycopg.Connection) -> list[list[tuple[Any, ...]]]:
    return [
        db.execute(
            'select id, kind, rule, scope_type, scope_value, status, human_edited, supersedes_id, created_at,'
            ' updated_at from lessons order by id'
        ).fetchall(),
        db.execute('select * from lesson_evidence order by lesson_id, episode_id').fetchall(),
        db.execute('select * from lesson_events order by id').fetchall(),
    ]


def seed_evidence(db: psycopg.Connection, lesson_id: int, rows: list[tuple[int, str]]) -> None:
    for episode, stance in rows:
        db.execute(
            'insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, %s)',
            (lesson_id, episode, stance),
        )


def merge_requests(env: Env) -> list[dict[str, Any]]:
    return [r for r in env.llm.requests if r['response_format']['json_schema']['name'] == 'merge']


def text_of(request: dict[str, Any]) -> str:
    return '\n'.join(m['content'] for m in request['messages'])


def run_apply(env: Env, r: reflect.Reflection) -> lessons.Applied | None:
    return lessons.apply(env.db, env.chat, env.embedder, EMBED_MODEL, r)


def two(env: Env, rule: str = RULE, **kw: Any) -> tuple[int, int, reflect.Reflection]:
    a, b = seed(env.db, ['first ask', 'second ask'])
    return a, b, refl(b, rule, **kw)


def test_first_correction_is_new_without_a_merge_request(env: Env) -> None:
    (e,) = seed(env.db, ['ask'])
    applied = run_apply(env, refl(e))
    assert applied == lessons.Applied('new', 1, 'candidate')
    assert merge_requests(env) == []
    assert lesson_rows(env.db) == [(1, 'behavior', RULE, 'global', None, 'candidate', False, None)]
    assert evidence(env.db, 1) == [(e, 'support')]
    assert events(env.db, 1) == [('new', e, None)]


@pytest.mark.parametrize('signal', ['remember', 'pushback'])
def test_a_new_lesson_is_a_candidate_whatever_its_signal(env: Env, signal: str) -> None:
    (e,) = seed(env.db, ['ask'])
    applied = run_apply(env, refl(e, signal=signal))
    assert applied == lessons.Applied('new', 1, 'candidate')
    assert lesson_rows(env.db)[0][5] == 'candidate'


def test_a_merge_new_with_near_lessons_is_a_candidate(env: Env) -> None:
    _a, _b, rb = two(env, signal='remember')
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge('new')
    applied = run_apply(env, rb)
    assert applied is not None
    assert applied.status == 'candidate'
    assert lesson_rows(env.db)[1][5] == 'candidate'


CWDS: list[str | None] = ['/home/ryan/code/x', '/home/ryan/code/y']


def spread(db: psycopg.Connection, n: int, cwds: list[str | None] = CWDS) -> list[int]:
    """`n` episodes, each in its own session on its own day, cycling through `cwds` for the project."""
    ids = []
    for i in range(n):
        (e,) = seed(db, [f'ask {i}'], sid=f'sess-{i}', cwd=cwds[i % len(cwds)])
        db.execute("update episodes set started_at = started_at + %s * interval '1 day' where id = %s", (i, e))
        ids.append(e)
    return ids


def reinforcing(env: Env, count: int) -> list[int]:
    """A fresh candidate lesson (#1) and `count` more episodes; episode ids, the first one starting the lesson."""
    eps = spread(env.db, count + 1)
    run_apply(env, refl(eps[0]))
    env.llm.replies['merge'] = merge('reinforce', 1, why='same rule again')
    return eps


def test_the_third_supporting_episode_makes_a_candidate_live(env: Env) -> None:
    a, b, c, d = reinforcing(env, 3)
    assert run_apply(env, refl(b)) == lessons.Applied('reinforce', 1, 'candidate')
    assert lesson_rows(env.db)[0][5] == 'candidate'
    assert [e[0] for e in events(env.db, 1)] == ['new', 'reinforce']
    assert run_apply(env, refl(c, signal='remember')) == lessons.Applied('reinforce', 1, 'live')
    assert lesson_rows(env.db)[0][5] == 'live'
    assert evidence(env.db, 1) == [(a, 'support'), (b, 'support'), (c, 'support')]
    assert events(env.db, 1) == [
        ('new', a, None),
        ('reinforce', b, 'same rule again'),
        ('reinforce', c, 'same rule again'),
        ('promote', c, None),
    ]
    run_apply(env, refl(d))
    assert [e[0] for e in events(env.db, 1)].count('promote') == 1
    assert lesson_rows(env.db)[0][5] == 'live'


def test_the_same_episode_applied_twice_counts_once(env: Env) -> None:
    _a, b, _c = reinforcing(env, 2)
    assert run_apply(env, refl(b)) is not None
    assert run_apply(env, refl(b)) is None
    assert lesson_rows(env.db)[0][5] == 'candidate'
    assert env.db.execute("select count(*) from lesson_evidence where stance = 'support'").fetchone() == (2,)


def test_a_contradiction_does_not_count_against_the_third_support(env: Env) -> None:
    a, b, c, d = spread(env.db, 4)
    lid = mk_lesson(env.db, RULE, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'contradict'), (c, 'support')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, refl(d))
    assert lesson_rows(env.db)[0][5] == 'live'
    assert [e[0] for e in events(env.db, lid)] == ['reinforce', 'promote']


def test_two_supports_and_a_contradiction_stay_a_candidate(env: Env) -> None:
    a, b, c = seed(env.db, ['one', 'two', 'three'])
    lid = mk_lesson(env.db, RULE, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'contradict')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, refl(c))
    assert lesson_rows(env.db)[0][5] == 'candidate'


def test_the_merge_schema_and_prompt_no_longer_ask_for_a_status() -> None:
    assert 'status' not in lessons.MERGE_SCHEMA['properties']
    assert 'status' not in lessons.MERGE_SCHEMA['required']
    assert 'Also give status' not in lessons.MERGE_SYSTEM


def test_a_reply_that_still_carries_a_status_is_accepted_and_ignored(env: Env) -> None:
    _a, _b, rb = two(env)
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = {**merge('new'), 'status': 'live'}
    applied = run_apply(env, rb)
    assert applied is not None
    assert applied.status == 'candidate'
    assert lesson_rows(env.db)[1][5] == 'candidate'


def test_a_status_in_a_reinforce_reply_does_not_promote(env: Env) -> None:
    _a, b, _c = reinforcing(env, 2)
    env.llm.replies['merge'] = {**merge('reinforce', 1), 'status': 'live'}
    run_apply(env, refl(b))
    assert lesson_rows(env.db)[0][5] == 'candidate'
    (request,) = merge_requests(env)
    text = text_of(request)
    assert RULE in text
    assert '#1' in text


def test_reinforce_keeps_a_killed_lesson_killed(env: Env) -> None:
    _a, b, rb = two(env)
    lid = mk_lesson(env.db, RULE, status='killed')
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, rb)
    assert lesson_rows(env.db)[0][5] == 'killed'
    assert evidence(env.db, lid) == [(b, 'support')]
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']


def test_reinforce_of_a_live_lesson_writes_no_promote(env: Env) -> None:
    _a, _b, rb = two(env)
    lid = mk_lesson(env.db, RULE, status='live')
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, rb)
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']


def test_reinforce_never_changes_a_human_edited_status(env: Env) -> None:
    a, b, c = seed(env.db, ['one', 'two', 'three'])
    lid = mk_lesson(env.db, RULE, status='candidate', edited=True)
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'support')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, refl(c))
    assert lesson_rows(env.db)[0][5] == 'candidate'
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']


def test_narrow_shrinks_the_old_scope_and_adds_a_new_lesson(env: Env) -> None:
    _a, b, rb = two(env, 'Use a cache in demo.')
    lid = mk_lesson(env.db, RULE)
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    applied = run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[3:5] == ('repo', 'demo')
    assert evidence(env.db, lid) == [(b, 'contradict')]
    assert events(env.db, lid) == [('narrow', b, 'repo:demo')]
    assert applied == lessons.Applied('narrow', new[0], 'candidate')
    assert evidence(env.db, new[0]) == [(b, 'support')]


def test_narrow_without_a_scope_leaves_it_and_still_adds_a_lesson(env: Env) -> None:
    _a, b, rb = two(env, 'Use a cache.')
    lid = mk_lesson(env.db, RULE)
    env.llm.replies['merge'] = merge('narrow', lid)
    run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[3:5] == ('global', None)
    assert evidence(env.db, lid) == [(b, 'contradict')]
    assert events(env.db, lid) == [('narrow', b, 'scope unchanged')]
    assert evidence(env.db, new[0]) == [(b, 'support')]


@pytest.mark.parametrize('status,edited', [('live', True), ('killed', False), ('replaced', False)])
@pytest.mark.parametrize('action', ['narrow', 'replace'])
def test_narrow_or_replace_of_a_guarded_lesson_becomes_new(env: Env, status: str, edited: bool, action: str) -> None:
    _a, _b, rb = two(env, 'Use a cache.', kind='decision')
    lid = mk_lesson(env.db, RULE, kind='decision', status=status, edited=edited)
    env.llm.replies['merge'] = merge(action, lid, ('repo', 'demo'))
    applied = run_apply(env, rb)
    rows = lesson_rows(env.db)
    assert rows[0] == (lid, 'decision', RULE, 'global', None, status, edited, None)
    assert len(rows) == 2
    assert applied is not None
    assert applied.action == 'new'
    assert rows[1][5] == 'candidate'
    assert evidence(env.db, lid) == []


def test_a_guard_reroute_adds_a_candidate_even_for_remember(env: Env) -> None:
    _a, _b, rb = two(env, 'Use a cache.', signal='remember')
    lid = mk_lesson(env.db, RULE, edited=True)
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[3:6] == ('global', None, 'live')
    assert new[5] == 'candidate'


def test_replace_of_a_decision_by_a_decision(env: Env) -> None:
    _a, b, rb = two(env, 'Use Redis.', kind='decision')
    lid = mk_lesson(env.db, 'Use Memcached.', kind='decision')
    env.llm.replies['merge'] = merge('replace', lid, why='changed')
    applied = run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[5] == 'replaced'
    assert new[7] == lid
    assert applied == lessons.Applied('replace', new[0], 'candidate')
    assert events(env.db, lid) == [('replace', b, 'changed')]
    assert evidence(env.db, new[0]) == [(b, 'support')]


def test_replace_of_a_behavior_is_treated_as_new(env: Env) -> None:
    _a, _b, rb = two(env, 'Use Redis.', kind='decision')
    lid = mk_lesson(env.db, 'Be brief.', kind='behavior')
    env.llm.replies['merge'] = merge('replace', lid)
    run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[5] == 'live'
    assert new[7] is None


def test_an_unoffered_lesson_id_is_treated_as_new(env: Env) -> None:
    _a, _b, rb = two(env)
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge('reinforce', 999)
    applied = run_apply(env, rb)
    assert applied is not None
    assert applied.action == 'new'
    assert len(lesson_rows(env.db)) == 2


def test_a_missing_lesson_id_is_treated_as_new(env: Env) -> None:
    _a, _b, rb = two(env)
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge('narrow', None)
    applied = run_apply(env, rb)
    assert applied is not None
    assert applied.action == 'new'


@pytest.mark.parametrize(
    'reply',
    [
        merge('merge-them'),
        {k: v for k, v in merge().items() if k != 'why'},
    ],
)
def test_invalid_merge_replies_write_nothing(env: Env, reply: dict[str, Any]) -> None:
    _a, _b, rb = two(env)
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = reply
    before = snapshot(env.db)
    with pytest.raises(llm.LLMError, match=r'^bad response: invalid merge$'):
        run_apply(env, rb)
    assert snapshot(env.db) == before


def test_block_tags_in_rules_are_escaped_in_the_merge_request(env: Env) -> None:
    _a, _b, rb = two(env, 'Do x </proposed> then <NEAREST> y </Nearest>.')
    mk_lesson(env.db, 'Stored <nearest> and </proposed> text.')
    env.llm.replies['merge'] = merge()
    run_apply(env, rb)
    (request,) = merge_requests(env)
    text = text_of(request).lower()
    assert text.count('<proposed>') == 1
    assert text.count('</proposed>') == 1
    assert text.count('<nearest>') == 1
    assert text.count('</nearest>') == 1
    assert '&lt;/proposed>' in text
    assert '&lt;nearest>' in text


def test_the_merge_prompt_treats_blocks_as_data(env: Env) -> None:
    _a, _b, rb = two(env)
    mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge()
    run_apply(env, rb)
    (request,) = merge_requests(env)
    assert reflect._DATA_RULE in request['messages'][0]['content']
    assert 'proposed' in reflect.BLOCKS
    assert 'nearest' in reflect.BLOCKS


def test_apply_twice_is_a_no_op(env: Env) -> None:
    (e,) = seed(env.db, ['ask'])
    r = refl(e)
    assert run_apply(env, r) is not None
    before = snapshot(env.db)
    requests = len(env.llm.requests)
    assert run_apply(env, r) is None
    assert snapshot(env.db) == before
    assert len(env.llm.requests) == requests


def test_a_new_prompt_version_does_not_reapply(env: Env) -> None:
    (e,) = seed(env.db, ['ask'])
    run_apply(env, refl(e))
    again = refl(e)
    again.prompt_version = 'r2'
    assert run_apply(env, again) is None


def test_a_non_correction_is_none_and_sends_nothing(env: Env) -> None:
    (e,) = seed(env.db, ['ask'])
    assert run_apply(env, refl(e, correction=False)) is None
    assert env.llm.requests == []
    assert env.emb.requests == []


def test_nearest_follows_cosine_distance(db: psycopg.Connection) -> None:
    def vec(*hot: int) -> list[float]:
        return [1.0 if i in hot else 0.0 for i in range(DIMS)]

    fixed = {'q': vec(0), 'a': vec(0, 1), 'b': vec(0), 'c': vec(1)}
    emb = FakeEmbed(fixed=fixed).start()
    try:
        embedder = embed.Embedder(emb.url, EMBED_MODEL)
        ids = {name: mk_lesson(db, name, status=s) for name, s in (('a', 'live'), ('c', 'killed'), ('b', 'replaced'))}
        lessons.ensure_embedded(db, embedder, EMBED_MODEL)
        (qvec,) = embedder.embed(['q'])
        db.execute(
            'insert into embeddings (text_sha256, model, embedding) values (%s, %s, %s::public.halfvec)',
            (embed.text_sha256('q'), EMBED_MODEL, embed.halfvec_literal(qvec)),
        )
        found = lessons.nearest(db, embed.text_sha256('q'), EMBED_MODEL)
        assert [x.id for x in found] == [ids['b'], ids['a'], ids['c']]
        assert [x.status for x in found] == ['replaced', 'live', 'killed']
        assert [x.id for x in lessons.nearest(db, embed.text_sha256('q'), EMBED_MODEL, k=1)] == [ids['b']]
        before = len(emb.inputs)
        lessons.ensure_embedded(db, embedder, EMBED_MODEL)
        assert len(emb.inputs) == before
    finally:
        emb.stop()


# --- the commands ---


def configure(cli_env: CliEnv, fake: FakeLLM, emb: FakeEmbed | None) -> None:
    text = f'llm_url = "{fake.url}"\nllm_model = "{MODEL}"\n'
    if emb is not None:
        text += f'embed_url = "{emb.url}"\nembed_model = "{EMBED_MODEL}"\n'
    cli_env.config.write_text(text)


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def test_reflect_prints_the_lesson_and_then_already_applied(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    (e,) = seed(db, ['add a cache'])
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(e))
    assert code == 0
    assert out.splitlines()[-1] == 'lesson new #1 (candidate)'
    code, out, _ = run(capsys, 'reflect', str(e))
    assert code == 0
    assert out.splitlines()[-1] == 'lesson already applied'


def test_reflect_dry_run_applies_nothing(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    (e,) = seed(db, ['add a cache'])
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(e), '--dry-run')
    assert code == 0
    assert 'lesson new' not in out
    assert 'lesson not stored' not in out
    assert lesson_rows(db) == []


def test_reflect_without_embed_config_says_not_stored(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    (e,) = seed(db, ['add a cache'])
    configure(cli_env, env.llm, None)
    code, out, _ = run(capsys, 'reflect', str(e))
    assert code == 0
    assert out.splitlines()[-1] == 'lesson not stored: embed_url and embed_model are not configured'
    assert lesson_rows(db) == []


def test_a_non_correction_without_embed_config_prints_no_lesson_line(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = serve()
    try:
        (e,) = seed(db, ['add a cache'])
        configure(cli_env, fake, None)
        code, out, _ = run(capsys, 'reflect', str(e))
    finally:
        fake.stop()
    assert code == 0
    assert out.splitlines()[-1] == 'lesson no'
    assert 'lesson not stored' not in out


def test_a_failing_merge_keeps_the_reflection_and_a_later_run_applies_it(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = seed(db, ['first ask', 'second ask'])
    run_apply(env, refl(a))
    reflect.save(db, refl(b))
    broken = FakeLLM(mode='500').start()
    try:
        configure(cli_env, broken, env.emb)
        code, _, err = run(capsys, 'reflect', str(b))
    finally:
        broken.stop()
    assert code == 1
    assert err.strip() == 'bdongle reflect: HTTP 500'
    assert reflect.get(db, b, MODEL) is not None
    assert len(lesson_rows(db)) == 1
    env.llm.replies['merge'] = merge('reinforce', 1)
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(b))
    assert code == 0
    assert out.splitlines()[-1] == 'lesson reinforce #1 (candidate)'


def test_an_invalid_merge_reply_under_reflect_exits_one(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = seed(db, ['first ask', 'second ask'])
    run_apply(env, refl(a))
    reflect.save(db, refl(b))
    env.llm.replies['merge'] = merge('bogus')
    configure(cli_env, env.llm, env.emb)
    before = snapshot(db)
    code, _, err = run(capsys, 'reflect', str(b))
    assert code == 1
    assert err.strip() == 'bdongle reflect: bad response: invalid merge'
    assert snapshot(db) == before
    assert reflect.get(db, b, MODEL) is not None


def test_embed_errors_under_reflect_exit_one(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    (e,) = seed(db, ['ask'])
    reflect.save(db, refl(e))
    broken = FakeEmbed(mode='500').start()
    try:
        configure(cli_env, env.llm, broken)
        code, _, err = run(capsys, 'reflect', str(e))
    finally:
        broken.stop()
    assert code == 1
    assert err.strip() == 'bdongle reflect: HTTP 500'
    assert reflect.get(db, e, MODEL) is not None


def test_lessons_list_filters_orders_and_hides(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b, c = seed(db, ['one', 'two', 'three'])
    l1 = mk_lesson(db, 'Be brief.', status='candidate')
    l2 = mk_lesson(db, 'Repo uses uv.', kind='fact', scope=('repo', 'demo'))
    mk_lesson(db, 'Old fact.', kind='fact', status='killed')
    mk_lesson(db, 'Older fact.', kind='fact', status='replaced')
    for lid, ep, stance in ((l2, a, 'support'), (l2, b, 'support'), (l1, a, 'support'), (l1, c, 'contradict')):
        db.execute('insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, %s)', (lid, ep, stance))
    code, out, _ = run(capsys, 'lessons', 'list')
    assert code == 0
    assert out.splitlines() == [
        '#2 live fact [repo:demo] Repo uses uv. (+2/-0, 1 session, 1 day, 1 repo)',
        '#1 candidate behavior [global] Be brief. (+1/-1, 1 session, 1 day, 1 repo)',
    ]
    _, out, _ = run(capsys, 'lessons', 'list', '--all')
    assert [line.split()[0] for line in out.splitlines()] == ['#2', '#1', '#3', '#4']
    _, out, _ = run(capsys, 'lessons', 'list', '--status', 'candidate')
    assert [line.split()[0] for line in out.splitlines()] == ['#1']
    _, out, _ = run(capsys, 'lessons', 'list', '--kind', 'fact')
    assert [line.split()[0] for line in out.splitlines()] == ['#2']
    _, out, _ = run(capsys, 'lessons', 'list', '--status', 'killed')
    assert [line.split()[0] for line in out.splitlines()] == ['#3']
    with pytest.raises(SystemExit):
        cli.main(['lessons', 'list', '--status', 'bogus'])


def test_lessons_show_prints_events_and_evidence(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b, c = spread(db, 3)
    run_apply(env, refl(a))
    env.llm.replies['merge'] = merge('reinforce', 1, why='same\x1b[31m rule')
    run_apply(env, refl(b))
    run_apply(env, refl(c))
    db.execute('update lessons set human_edited = true where id = 1')
    code, out, _ = run(capsys, 'lessons', 'show', '1')
    assert code == 0
    lines = out.splitlines()
    assert lines[0] == '#1 live behavior [global]'
    assert lines[1] == RULE
    assert lines[2] == 'sightings: 3 episodes, 3 sessions, 3 days, 2 repos, 0 contradicts'
    assert lines[3] == 'edited by hand'
    first, last = lines.index('events:'), lines.index('evidence:')
    ev = lines[first + 1 : last]
    assert [line[17:] for line in ev] == [
        f'new episode {a}',
        f'reinforce episode {b}: same rule',
        f'reinforce episode {c}: same rule',
        f'promote episode {c}',
    ]
    assert '\x1b' not in out
    tail = lines[last + 1 :]
    assert [t[:2] for t in tail] == ['+ ', '+ ', '+ ']
    assert tail[0][2:].startswith(f'{a} ')


def test_lessons_show_links_supersession(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    old = mk_lesson(db, 'Use Memcached.', kind='decision', status='replaced')
    new = mk_lesson(db, 'Use Redis.', kind='decision')
    db.execute('update lessons set supersedes_id = %s where id = %s', (old, new))
    _, out, _ = run(capsys, 'lessons', 'show', str(new))
    assert f'supersedes #{old}' in out.splitlines()
    _, out, _ = run(capsys, 'lessons', 'show', str(old))
    assert f'replaced by #{new}' in out.splitlines()


def test_lessons_show_missing_id(cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run(capsys, 'lessons', 'show', '42')
    assert code == 1
    assert err.strip() == 'bdongle lessons: no lesson 42'


@pytest.mark.parametrize('value', [None, '', '  ', 7])
def test_narrow_to_a_place_without_a_name_is_invalid(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str], value: Any
) -> None:
    _a, b, _rb = two(env)
    lid = mk_lesson(db, RULE)
    reflect.save(db, refl(b, 'Use a cache.'))
    reply = merge('narrow', lid)
    reply['new_scope_type'], reply['new_scope_value'] = 'repo', value
    env.llm.replies['merge'] = reply
    configure(cli_env, env.llm, env.emb)
    before = snapshot(db)
    code, _, err = run(capsys, 'reflect', str(b))
    assert code == 1
    assert err.strip() == 'bdongle reflect: bad response: invalid merge'
    assert snapshot(db) == before
    assert len(lesson_rows(db)) == 1


def test_a_narrow_may_never_widen_to_global(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    _a, b, _rb = two(env)
    lid = mk_lesson(db, RULE, scope=('repo', 'demo'))
    reflect.save(db, refl(b, 'Use a cache.'))
    env.llm.replies['merge'] = merge('narrow', lid, ('global', ''))
    configure(cli_env, env.llm, env.emb)
    before = snapshot(db)
    code, _, err = run(capsys, 'reflect', str(b))
    assert code == 1
    assert err.strip() == 'bdongle reflect: bad response: invalid merge'
    assert snapshot(db) == before
    assert len(lesson_rows(db)) == 1


def test_prompt_on_a_stored_correction_shows_the_merge_and_no_false_note(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = seed(db, ['first ask', 'second ask'])
    run_apply(env, refl(a))
    reflect.save(db, refl(b))
    env.llm.replies['merge'] = merge('reinforce', 1)
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(b), '--prompt')
    assert code == 0
    assert '--- prompt merge ---' in out
    assert 'no request was sent' not in out


def test_prompt_on_a_stored_applied_correction_keeps_the_note(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    (a,) = seed(db, ['first ask'])
    reflect.save(db, refl(a))
    run_apply(env, refl(a))
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(a), '--prompt')
    assert code == 0
    assert 'no request was sent' in out
    assert '--- prompt' not in out


def after_merge(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    """Run `change()` right after the merge call returns, as another process would while the model was thinking."""
    real = lessons._ask_merge

    def wrapped(*args: Any, **kwargs: Any) -> Any:
        found = real(*args, **kwargs)
        change()
        return found

    monkeypatch.setattr(lessons, '_ask_merge', wrapped)


def test_a_lesson_killed_during_the_merge_call_is_guarded(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _a, _b, rb = two(env, 'Use a cache.')
    lid = mk_lesson(env.db, RULE)
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    after_merge(monkeypatch, lambda: env.db.execute("update lessons set status = 'killed' where id = %s", (lid,)))
    applied = run_apply(env, rb)
    old, new = lesson_rows(env.db)
    assert old[3:6] == ('global', None, 'killed')
    assert evidence(env.db, lid) == []
    assert applied == lessons.Applied('new', new[0], 'candidate')


def test_a_lesson_hand_edited_during_the_merge_call_keeps_its_status(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _a, _b, rb = two(env)
    lid = mk_lesson(env.db, RULE, status='candidate')
    env.llm.replies['merge'] = merge('reinforce', lid)
    after_merge(monkeypatch, lambda: env.db.execute('update lessons set human_edited = true where id = %s', (lid,)))
    run_apply(env, rb)
    assert lesson_rows(env.db)[0][5] == 'candidate'
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']


def test_an_episode_applied_during_the_merge_call_writes_nothing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    _a, b, rb = two(env)
    lid = mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge('new')

    seen: list[Any] = []

    def other_process() -> None:
        env.db.execute(
            "insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, 'support')", (lid, b)
        )
        seen.append(snapshot(env.db))

    after_merge(monkeypatch, other_process)
    assert run_apply(env, rb) is None
    assert snapshot(env.db) == seen[0]


def test_the_third_support_promotes_a_seeded_candidate(env: Env) -> None:
    a, b, c = spread(env.db, 3)
    lid = mk_lesson(env.db, RULE, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'support')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    applied = run_apply(env, refl(c))
    assert applied == lessons.Applied('reinforce', lid, 'live')
    assert [e[0] for e in events(env.db, lid)] == ['reinforce', 'promote']


@pytest.mark.parametrize('status,edited', [('killed', False), ('replaced', False), ('candidate', True)])
def test_three_supports_never_override_a_veto_or_a_hand_edit(env: Env, status: str, edited: bool) -> None:
    a, b, c = spread(env.db, 3)
    lid = mk_lesson(env.db, RULE, status=status, edited=edited)
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'support')])
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, refl(c, signal='remember'))
    assert lesson_rows(env.db)[0][5] == status
    assert 'promote' not in [e[0] for e in events(env.db, lid)]


def _threaded(env: Env, rb: reflect.Reflection) -> tuple[threading.Thread, list[Any]]:
    out: list[Any] = []
    thread = threading.Thread(target=lambda: out.append(run_apply(env, rb)))
    thread.start()
    return thread, out


def test_two_applies_of_one_episode_write_one_support_row(env: Env, test_schema: str) -> None:
    _a, b, rb = two(env)
    lid = mk_lesson(env.db, 'Be brief.')
    env.llm.replies['merge'] = merge('new')
    other = psycopg.connect(schema_url(test_schema))
    try:
        other.execute('select pg_advisory_xact_lock(%s, %s)', (lessons.APPLY_LOCK_CLASS, b))
        thread, out = _threaded(env, rb)
        time.sleep(1)
        other.execute(
            "insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, 'support')", (lid, b)
        )
        other.commit()
    finally:
        other.close()
    thread.join(timeout=30)
    assert out == [None]
    assert env.db.execute('select count(*) from lesson_evidence where episode_id = %s', (b,)).fetchone() == (1,)
    assert len(lesson_rows(env.db)) == 1


def test_a_target_killed_by_another_connection_is_locked_and_reread(env: Env, test_schema: str) -> None:
    _a, _b, rb = two(env, 'Use a cache.')
    lid = mk_lesson(env.db, RULE)
    lessons.ensure_embedded(env.db, env.embedder, EMBED_MODEL)
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    other = psycopg.connect(schema_url(test_schema))
    try:
        other.execute("update lessons set status = 'killed' where id = %s", (lid,))
        thread, out = _threaded(env, rb)
        time.sleep(1)
        other.commit()
    finally:
        other.close()
    thread.join(timeout=30)
    old, new = lesson_rows(env.db)
    assert old[3:6] == ('global', None, 'killed')
    assert evidence(env.db, lid) == []
    assert out == [lessons.Applied('new', new[0], 'candidate')]


def test_reflect_prints_the_action_taken_for_a_narrow(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    _a, b, _rb = two(env)
    lid = mk_lesson(db, RULE)
    reflect.save(db, refl(b, 'Use a cache.'))
    env.llm.replies['merge'] = merge('narrow', lid, ('repo', 'demo'))
    configure(cli_env, env.llm, env.emb)
    code, out, _ = run(capsys, 'reflect', str(b))
    assert code == 0
    assert out.splitlines()[-1] == 'lesson narrow #2 (candidate)'


def test_lessons_list_shows_candidate_after_two_and_live_after_three_as_in_try_it(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b, c = spread(db, 3)
    configure(cli_env, env.llm, env.emb)
    env.llm.replies['merge'] = merge('reinforce', 1)
    for ep in (a, b):
        reflect.save(db, refl(ep))
        assert run(capsys, 'reflect', str(ep))[0] == 0
    assert run(capsys, 'lessons', 'list')[1].splitlines() == [
        f'#1 candidate behavior [global] {RULE} (+2/-0, 2 sessions, 2 days, 2 repos)'
    ]
    reflect.save(db, refl(c))
    assert run(capsys, 'reflect', str(c))[0] == 0
    assert run(capsys, 'lessons', 'list')[1].splitlines() == [
        f'#1 live behavior [global] {RULE} (+3/-0, 3 sessions, 3 days, 2 repos)'
    ]


def test_supports_are_counted_after_the_lesson_lock(env: Env, test_schema: str) -> None:
    a, b, c = spread(env.db, 3)
    lid = mk_lesson(env.db, RULE, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support')])
    lessons.ensure_embedded(env.db, env.embedder, EMBED_MODEL)
    env.llm.replies['merge'] = merge('reinforce', lid)
    other = psycopg.connect(schema_url(test_schema))
    try:
        other.execute('select id from lessons where id = %s for update', (lid,))
        thread, out = _threaded(env, refl(c))
        time.sleep(1)
        other.execute(
            "insert into lesson_evidence (lesson_id, episode_id, stance) values (%s, %s, 'support')", (lid, b)
        )
        other.commit()
    finally:
        other.close()
    thread.join(timeout=30)
    assert out == [lessons.Applied('reinforce', lid, 'live')]
    assert lesson_rows(env.db)[0][5] == 'live'
    assert [e[0] for e in events(env.db, lid)] == ['reinforce', 'promote']


@pytest.mark.parametrize(
    ('scope_type', 'value', 'want'),
    [
        ('repo', '~/code/nixos', 'nixos'),
        ('repo', 'home-depot/thd-code-context', 'thd-code-context'),
        ('repo', 'resume external title only', None),
        ('repo', 'nixos:terminal', None),
        ('repo', 'HugeOS (excluding x)', None),
        ('org', ' acme ', 'acme'),
        ('org', 'one-thd (excluding y)', None),
        ('org', 'acme/web', None),
        ('language', 'Java', 'java'),
        ('language', 'c sharp', None),
    ],
)
def test_place_value(scope_type: str, value: str, want: str | None) -> None:
    assert lessons.place_value(scope_type, value) == want


def narrow_in(env: Env, cwd: str | None, scope: tuple[str, str]) -> tuple[int, int]:
    _a, b = seed(env.db, ['first ask', 'second ask'], cwd=cwd)
    lid = mk_lesson(env.db, RULE)
    env.llm.replies['merge'] = merge('narrow', lid, scope)
    run_apply(env, refl(b, 'Use a cache in demo.'))
    return lid, b


def test_narrow_to_prose_uses_the_episode_repo(env: Env) -> None:
    lid, b = narrow_in(env, '/home/ryan/code/demo', ('repo', 'terminals and other exempt apps'))
    old, new = lesson_rows(env.db)
    assert old[3:5] == ('repo', 'demo')
    assert events(env.db, lid) == [('narrow', b, 'repo:demo')]
    assert new[2] == 'Use a cache in demo.'


def test_narrow_to_prose_without_a_project_leaves_the_scope(env: Env) -> None:
    lid, b = narrow_in(env, None, ('repo', 'terminals and other exempt apps'))
    old, new = lesson_rows(env.db)
    assert old[3:5] == ('global', None)
    (event,) = events(env.db, lid)
    assert event[0] == 'narrow'
    assert event[2].startswith('scope unchanged (not a place:')
    assert new[5] == 'candidate'
    assert evidence(env.db, new[0]) == [(b, 'support')]


def test_narrow_to_a_path_stores_the_repo_name(env: Env) -> None:
    narrow_in(env, None, ('repo', '~/code/demo'))
    assert lesson_rows(env.db)[0][3:5] == ('repo', 'demo')


def test_org_narrow_to_prose_leaves_the_scope_even_with_a_project(env: Env) -> None:
    lid, _ = narrow_in(env, '/home/ryan/code/demo', ('org', 'one-thd (excluding y)'))
    assert lesson_rows(env.db)[0][3:5] == ('global', None)
    assert events(env.db, lid)[0][2].startswith('scope unchanged (not a place:')


def test_org_narrow_to_a_name_is_stored(env: Env) -> None:
    lid, b = narrow_in(env, None, ('org', 'acme'))
    assert lesson_rows(env.db)[0][3:5] == ('org', 'acme')
    assert events(env.db, lid) == [('narrow', b, 'org:acme')]


def test_the_merge_prompt_asks_for_a_bare_place() -> None:
    assert 'never a condition' in lessons.MERGE_SYSTEM


def rescope_fixture(db: psycopg.Connection) -> dict[str, int]:
    # third has the lower episode id but the later evidence: created_at order and episode_id order disagree.
    third_ep = seed(db, ['c'], sid='s-third', cwd='/home/ryan/code/third')[0]
    other_ep = seed(db, ['a'], sid='s-other', cwd='/home/ryan/code/other')[0]
    home_ep = seed(db, ['d'], sid='s-home', cwd=None)[0]
    ids = {
        'path': mk_lesson(db, 'R1', scope=('repo', '~/code/demo')),
        'prose': mk_lesson(db, 'R2', scope=('repo', 'prose only here')),
        'noev': mk_lesson(db, 'R3', scope=('repo', 'prose with no evidence')),
        'home': mk_lesson(db, 'R4', scope=('repo', 'prose two')),
        'org': mk_lesson(db, 'R5', scope=('org', 'one-thd (x)')),
        'edited': mk_lesson(db, 'R6', scope=('repo', '~/code/x'), edited=True),
        'clean': mk_lesson(db, 'R7', scope=('repo', 'demo')),
    }
    seed_evidence(db, ids['prose'], [(other_ep, 'support'), (third_ep, 'support')])
    db.execute(
        "update lesson_evidence set created_at = now() - interval '1 day' where lesson_id = %s and episode_id = %s",
        (ids['prose'], other_ep),
    )
    seed_evidence(db, ids['home'], [(home_ep, 'support')])
    seed_evidence(db, ids['org'], [(other_ep, 'support')])
    return ids


def scopes(db: psycopg.Connection) -> dict[int, tuple[str, str | None]]:
    rows = db.execute('select id, scope_type, scope_value from lessons order by id').fetchall()
    return {i: (t, v) for i, t, v in rows}


def test_rescope_lists_then_applies_then_finds_nothing(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = rescope_fixture(db)
    before = snapshot(db)
    code, out, _ = run(capsys, 'lessons', 'rescope')
    assert code == 0
    lines = out.splitlines()
    assert len(lines) == 6
    assert lines[0] == f'#{ids["path"]} live repo:~/code/demo → repo:demo'
    assert lines[-1] == 'would rescope 2, left 3'
    assert snapshot(db) == before

    code, out, _ = run(capsys, 'lessons', 'rescope', '--apply')
    assert code == 0
    assert out.splitlines()[-1] == 'rescoped 2, left 3'
    got = scopes(db)
    assert got[ids['path']] == ('repo', 'demo')
    assert got[ids['prose']] == ('repo', 'other')
    assert got[ids['noev']] == ('repo', 'prose with no evidence')
    assert got[ids['home']] == ('repo', 'prose two')
    assert got[ids['org']] == ('org', 'one-thd (x)')
    assert got[ids['edited']] == ('repo', '~/code/x')
    assert events(db, ids['path']) == [('rescope', None, 'repo:~/code/demo → repo:demo')]
    assert events(db, ids['prose']) == [('rescope', None, 'repo:prose only here → repo:other')]
    assert events(db, ids['edited']) == []
    assert events(db, ids['noev']) == []

    code, out, _ = run(capsys, 'lessons', 'rescope', '--apply')
    assert code == 0
    assert out.splitlines()[-1] == 'rescoped 0, left 3'


def test_rescope_left_lines_say_no_place(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = rescope_fixture(db)
    _, out, _ = run(capsys, 'lessons', 'rescope')
    assert f'#{ids["noev"]} live repo:prose with no evidence → left (no place)' in out.splitlines()


def test_rescope_event_is_allowed_and_unknown_actions_are_not(db: psycopg.Connection) -> None:
    lid = mk_lesson(db, 'R')
    db.execute("insert into lesson_events (lesson_id, action) values (%s, 'rescope')", (lid,))
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute("insert into lesson_events (lesson_id, action) values (%s, 'bogus')", (lid,))


def narrow_from(
    env: Env, cwd: str | None, old: tuple[str, str | None], new: tuple[str, str]
) -> tuple[int, int, list[tuple[Any, ...]]]:
    _a, b = seed(env.db, ['first ask', 'second ask'], cwd=cwd)
    lid = mk_lesson(env.db, RULE, scope=old)
    env.llm.replies['merge'] = merge('narrow', lid, new)
    run_apply(env, refl(b, 'Use a cache in demo.'))
    return lid, b, lesson_rows(env.db)


def test_a_narrow_never_moves_a_repo_lesson_to_another_repo_by_prose(env: Env) -> None:
    lid, b, rows = narrow_from(
        env, '/home/ryan/code/client-b-app', ('repo', 'client-a-app'), ('repo', 'only the settings page')
    )
    assert rows[0][3:5] == ('repo', 'client-a-app')
    assert events(env.db, lid) == [
        ('narrow', b, 'scope unchanged (not inside repo:client-a-app: only the settings page)')
    ]


def test_a_narrow_never_moves_a_repo_lesson_to_another_clean_repo(env: Env) -> None:
    lid, b, rows = narrow_from(env, '/home/ryan/code/demo', ('repo', 'x'), ('repo', 'other'))
    assert rows[0][3:5] == ('repo', 'x')
    assert events(env.db, lid) == [('narrow', b, 'scope unchanged (not inside repo:x: other)')]


def test_a_narrow_of_a_repo_lesson_to_the_same_repo_is_kept(env: Env) -> None:
    lid, _b, rows = narrow_from(env, '/home/ryan/code/demo', ('repo', 'Demo'), ('repo', 'prose about demo'))
    assert rows[0][3:5] == ('repo', 'Demo')
    assert events(env.db, lid) == [('narrow', _b, 'repo:Demo')]
    assert len(rows) == 2


def test_a_narrow_of_an_org_lesson_to_a_repo_leaves_it(env: Env) -> None:
    lid, b, rows = narrow_from(env, '/home/ryan/code/demo', ('org', 'acme'), ('repo', 'demo'))
    assert rows[0][3:5] == ('org', 'acme')
    assert events(env.db, lid) == [('narrow', b, 'scope unchanged (not inside org:acme: demo)')]


def test_a_narrow_of_an_org_lesson_to_the_same_org_is_kept(env: Env) -> None:
    lid, b, rows = narrow_from(env, None, ('org', 'acme'), ('org', 'acme'))
    assert rows[0][3:5] == ('org', 'acme')
    assert events(env.db, lid) == [('narrow', b, 'org:acme')]


def test_a_global_lesson_narrowed_with_prose_takes_the_episode_repo(env: Env) -> None:
    lid, b, rows = narrow_from(env, '/home/ryan/code/demo', ('global', None), ('repo', 'only on fridays'))
    assert rows[0][3:5] == ('repo', 'demo')
    assert events(env.db, lid) == [('narrow', b, 'repo:demo')]


def test_a_language_lesson_can_narrow_to_a_repo(env: Env) -> None:
    _, _, rows = narrow_from(env, None, ('language', 'python'), ('repo', 'demo'))
    assert rows[0][3:5] == ('repo', 'demo')


def test_the_episode_repo_fallback_drops_a_git_suffix(env: Env) -> None:
    _, _, rows = narrow_from(env, '/home/ryan/code/demo.git', ('global', None), ('repo', 'only on fridays'))
    assert rows[0][3:5] == ('repo', 'demo')


@pytest.mark.parametrize(
    ('value', 'want'),
    [
        ('rbalch/brain-dongle.git', 'brain-dongle'),
        ('brain-dongle.git', 'brain-dongle'),
        ('git@github.com:rbalch/brain-dongle.git', None),
        ('.git', None),
    ],
)
def test_place_value_drops_one_git_suffix(value: str, want: str | None) -> None:
    assert lessons.place_value('repo', value) == want


def test_rescope_cuts_a_long_old_value_to_sixty_characters(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    lid = mk_lesson(db, 'R', scope=('repo', 'x' * 100 + ' prose'))
    _, out, _ = run(capsys, 'lessons', 'rescope')
    assert out.splitlines()[0] == f'#{lid} live repo:{"x" * 60} → left (no place)'


def test_rescope_skips_a_row_that_changed_between_the_read_and_the_write(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    lid = mk_lesson(db, 'R', scope=('repo', '~/code/demo'))
    real = lessons.place_value

    def meddle(scope_type: str, value: str | None) -> str | None:
        db.execute("update lessons set scope_value = 'edited-meanwhile' where id = %s", (lid,))
        return real(scope_type, value)

    monkeypatch.setattr(lessons, 'place_value', meddle)
    rows = lessons.rescope(db, True)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(lid, 'skipped')]
    assert scopes(db)[lid] == ('repo', 'edited-meanwhile')
    assert events(db, lid) == []


def test_a_language_lesson_never_moves_to_another_language(env: Env) -> None:
    lid, b, rows = narrow_from(env, None, ('language', 'python'), ('language', 'java'))
    assert rows[0][3:5] == ('language', 'python')
    assert events(env.db, lid) == [('narrow', b, 'scope unchanged (not inside language:python: java)')]


def test_a_language_lesson_narrowed_to_itself_is_narrowed(env: Env) -> None:
    lid, _b, rows = narrow_from(env, None, ('language', 'Python'), ('language', 'python'))
    assert events(env.db, lid)[0][2] != 'scope unchanged (not inside language:Python: python)'
    assert rows[0][3:5] == ('language', 'python')


def _meddle(db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch, lid: int, statement: LiteralString) -> None:
    real = lessons.place_value

    def meddle(scope_type: str, value: str | None) -> str | None:
        db.execute(statement, (lid,))
        return real(scope_type, value)

    monkeypatch.setattr(lessons, 'place_value', meddle)


def test_rescope_does_not_count_a_row_whose_value_changed_meanwhile(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lid = mk_lesson(db, 'R', scope=('repo', '~/code/demo'))
    _meddle(db, monkeypatch, lid, "update lessons set scope_value = 'elsewhere' where id = %s")
    code, out, _ = run(capsys, 'lessons', 'rescope', '--apply')
    assert code == 0
    assert out.splitlines() == [f'#{lid} live repo:~/code/demo → skipped (changed)', 'rescoped 0, left 0']


def test_rescope_does_not_write_a_row_that_became_hand_edited_meanwhile(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    lid = mk_lesson(db, 'R', scope=('repo', '~/code/demo'))
    _meddle(db, monkeypatch, lid, 'update lessons set human_edited = true where id = %s')
    code, out, _ = run(capsys, 'lessons', 'rescope', '--apply')
    assert code == 0
    assert out.splitlines() == [f'#{lid} live repo:~/code/demo → skipped (changed)', 'rescoped 0, left 0']
    assert scopes(db)[lid] == ('repo', '~/code/demo')
    assert events(db, lid) == []


def sessions_on(db: psycopg.Connection, plan: list[tuple[str, str | None, int]]) -> list[int]:
    """One episode per (sid, cwd, day offset)."""
    ids = []
    for sid, cwd, offset in plan:
        (e,) = seed(db, [f'ask {sid}'], sid=sid, cwd=cwd)
        db.execute("update episodes set started_at = started_at + %s * interval '1 day' where id = %s", (offset, e))
        ids.append(e)
    return ids


def one_session(db: psycopg.Connection, n: int, cwd: str | None = '/home/ryan/code/x') -> list[int]:
    return seed(db, [f'ask {i}' for i in range(n)], sid='sess-one', cwd=cwd)


def candidate(env: Env, eps: list[int], scope: tuple[str, str | None] = ('global', None)) -> int:
    lid = mk_lesson(env.db, RULE, status='candidate', scope=scope)
    seed_evidence(env.db, lid, [(e, 'support') for e in eps])
    return lid


def third(env: Env, scope: tuple[str, str | None], plan: list[tuple[str, str | None, int]]) -> tuple[int, str | None]:
    """A candidate with the first two of `plan` as support; applies the third. Returns (id, reason after)."""
    a, b, c = sessions_on(env.db, plan)
    lid = candidate(env, [a, b], scope)
    env.llm.replies['merge'] = merge('reinforce', lid)
    run_apply(env, refl(c))
    return lid, lessons.qualifies(env.db, lid)


def status_of(env: Env, lid: int) -> str:
    row = env.db.execute('select status from lessons where id = %s', (lid,)).fetchone()
    assert row is not None
    return row[0]


def promotes(env: Env, lid: int) -> int:
    return [e[0] for e in events(env.db, lid)].count('promote')


REPO_X = ('repo', 'x')
X, Y = '/home/ryan/code/x', '/home/ryan/code/y'


def test_three_supports_in_one_session_on_one_day_stay_a_candidate(env: Env) -> None:
    a, b, c = one_session(env.db, 3)
    lid = candidate(env, [a, b], REPO_X)
    env.llm.replies['merge'] = merge('reinforce', lid)
    assert run_apply(env, refl(c)) == lessons.Applied('reinforce', lid, 'candidate')
    assert promotes(env, lid) == 0
    assert lessons.qualifies(env.db, lid) == '1 session, 1 day'
    g = candidate(env, [a, b, c])
    assert lessons.qualifies(env.db, g) == '1 session, 1 day, 1 repo'


def test_two_episodes_are_reported_with_the_other_gaps(env: Env) -> None:
    a, b = one_session(env.db, 2)
    lid = candidate(env, [a, b])
    assert lessons.qualifies(env.db, lid) == '2 episodes, 1 session, 1 day, 1 repo'


def test_three_supports_from_two_sessions_on_one_day_stay_a_candidate(env: Env) -> None:
    lid, reason = third(env, REPO_X, [('s1', X, 0), ('s2', X, 0), ('s3', X, 0)])
    assert reason == '1 day'
    assert status_of(env, lid) == 'candidate'
    assert promotes(env, lid) == 0


def test_two_sessions_on_two_days_go_live_with_one_promote(env: Env) -> None:
    lid, reason = third(env, REPO_X, [('s1', X, 0), ('s2', X, 1), ('s3', X, 1)])
    assert reason is None
    assert status_of(env, lid) == 'live'
    assert promotes(env, lid) == 1


def test_a_global_lesson_in_one_repo_stays_a_candidate(env: Env) -> None:
    lid, reason = third(env, ('global', None), [('s1', X, 0), ('s2', X, 1), ('s3', X, 1)])
    assert reason == '1 repo'
    assert status_of(env, lid) == 'candidate'


def test_a_global_lesson_across_two_repos_goes_live(env: Env) -> None:
    lid, reason = third(env, ('global', None), [('s1', X, 0), ('s2', Y, 1), ('s3', X, 1)])
    assert reason is None
    assert status_of(env, lid) == 'live'
    assert promotes(env, lid) == 1


def test_repos_count_by_last_path_part_and_skip_a_null_project(env: Env) -> None:
    a, b, c = sessions_on(env.db, [('s1', '~/code/a', 0), ('s2', '/srv/a', 1), ('s3', None, 2)])
    lid = candidate(env, [a, b, c])
    assert lessons.sightings(env.db, lid) == lessons.Sightings(3, 3, 3, 1, 0, 0)


@pytest.fixture
def new_york(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv('TZ', 'America/New_York')
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(('first', 'second', 'days'), [('03:00', '05:00', 2), ('05:00', '20:00', 1)])
def test_days_are_local_days(env: Env, new_york: None, first: str, second: str, days: int) -> None:
    a, b = sessions_on(env.db, [('s1', X, 0), ('s2', X, 0)])
    for ep, hhmm in ((a, first), (b, second)):
        env.db.execute('update episodes set started_at = %s where id = %s', (f'2026-01-10 {hhmm}+00', ep))
    lid = candidate(env, [a, b])
    assert lessons.sightings(env.db, lid).days == days


def test_sightings_count_contradicts_separately(env: Env) -> None:
    a, b, c = sessions_on(env.db, [('s1', X, 0), ('s2', Y, 1), ('s3', '/home/ryan/code/z', 2)])
    lid = mk_lesson(env.db, RULE, status='candidate')
    seed_evidence(env.db, lid, [(a, 'support'), (b, 'contradict'), (c, 'contradict')])
    assert lessons.sightings(env.db, lid) == lessons.Sightings(1, 1, 1, 1, 2, 0)


def test_lessons_list_line_shape_and_singular(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b, c = spread(db, 3)
    live = mk_lesson(db, RULE)
    seed_evidence(db, live, [(a, 'support'), (b, 'support'), (c, 'support')])
    (d, e) = one_session(db, 2, cwd=X)[:2]
    cand = mk_lesson(db, 'Be brief.', status='candidate', scope=REPO_X)
    seed_evidence(db, cand, [(d, 'support'), (e, 'support')])
    _, out, _ = run(capsys, 'lessons', 'list')
    assert out.splitlines() == [
        f'#{live} live behavior [global] {RULE} (+3/-0, 3 sessions, 3 days, 2 repos)',
        f'#{cand} candidate behavior [repo:x] Be brief. (+2/-0, 1 session, 1 day, 1 repo)',
    ]


def test_lessons_show_says_why_a_candidate_is_not_live(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = one_session(db, 2)
    lid = candidate(env, [a, b], REPO_X)
    _, out, _ = run(capsys, 'lessons', 'show', str(lid))
    lines = out.splitlines()
    assert lines[2] == 'sightings: 2 episodes, 1 session, 1 day, 1 repo, 0 contradicts'
    assert lines[3] == 'not live yet: 2 episodes, 1 session, 1 day'
    live = mk_lesson(db, 'Be brief.', scope=REPO_X)
    _, out, _ = run(capsys, 'lessons', 'show', str(live))
    assert 'not live yet' not in out


def test_qualifies_fails_closed_for_a_missing_lesson(env: Env) -> None:
    assert lessons.qualifies(env.db, 9999) == 'no lesson'


def test_lessons_show_prints_evidence_dates_in_local_time(
    db: psycopg.Connection, cli_env: CliEnv, env: Env, new_york: None, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = sessions_on(db, [('s1', X, 0), ('s2', X, 0)])
    for ep, hhmm in ((a, '03:00'), (b, '05:00')):
        db.execute('update episodes set started_at = %s where id = %s', (f'2026-01-10 {hhmm}+00', ep))
    lid = candidate(env, [a, b], REPO_X)
    _, out, _ = run(capsys, 'lessons', 'show', str(lid))
    assert '2 days' in out
    evidence_lines = out.splitlines()[out.splitlines().index('evidence:') + 1 :]
    assert [line.split()[2:4] for line in evidence_lines] == [['2026-01-09', '22:00'], ['2026-01-10', '00:00']]


def requalify_fixture(db: psycopg.Connection) -> dict[str, int]:
    """One live lesson of each kind of case; `weak` has three supports from one session."""
    weak_eps = one_session(db, 3)
    ok_eps = sessions_on(db, [('rq-a', '/home/ryan/code/x', 0), ('rq-b', '/home/ryan/code/x', 1), ('rq-c', None, 2)])
    ids = {
        'weak': mk_lesson(db, 'W rule', scope=('repo', 'x')),
        'ok': mk_lesson(db, 'O rule', scope=('repo', 'x')),
        'edited': mk_lesson(db, 'E rule', scope=('repo', 'x'), edited=True),
        'cand': mk_lesson(db, 'C rule', scope=('repo', 'x'), status='candidate'),
        'killed': mk_lesson(db, 'K rule', scope=('repo', 'x'), status='killed'),
        'replaced': mk_lesson(db, 'P rule', scope=('repo', 'x'), status='replaced'),
    }
    for key in ('weak', 'edited', 'cand', 'killed', 'replaced'):
        seed_evidence(db, ids[key], [(e, 'support') for e in weak_eps])
    seed_evidence(db, ids['ok'], [(e, 'support') for e in ok_eps])
    return ids


def status_by_id(db: psycopg.Connection, lesson_id: int) -> str:
    row = db.execute('select status from lessons where id = %s', (lesson_id,)).fetchone()
    assert row is not None
    return row[0]


def test_requalify_lists_then_applies_then_finds_nothing(db: psycopg.Connection) -> None:
    ids = requalify_fixture(db)
    before = snapshot(db)
    rows = lessons.requalify(db, False)
    assert [(r.lesson_id, r.reason, r.outcome) for r in rows] == [(ids['weak'], '1 session, 1 day', 'demote')]
    assert (rows[0].kind, rows[0].scope_type, rows[0].scope_value, rows[0].rule) == ('behavior', 'repo', 'x', 'W rule')
    assert snapshot(db) == before

    rows = lessons.requalify(db, True)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(ids['weak'], 'demote')]
    assert status_by_id(db, ids['weak']) == 'candidate'
    assert events(db, ids['weak']) == [('demote', None, '1 session, 1 day')]
    for key, status in (
        ('ok', 'live'),
        ('edited', 'live'),
        ('cand', 'candidate'),
        ('killed', 'killed'),
        ('replaced', 'replaced'),
    ):
        assert status_by_id(db, ids[key]) == status
        assert events(db, ids[key]) == []

    assert lessons.requalify(db, True) == []


def _once_after_read(monkeypatch: pytest.MonkeyPatch, change: Any) -> None:
    real = lessons.qualifies
    calls: list[int] = []

    def wrapper(conn: psycopg.Connection, lesson_id: int) -> str | None:
        got = real(conn, lesson_id)
        if not calls:
            calls.append(lesson_id)
            change()
        return got

    monkeypatch.setattr(lessons, 'qualifies', wrapper)


def test_requalify_skips_a_lesson_hand_edited_between_read_and_write(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = requalify_fixture(db)
    _once_after_read(
        monkeypatch, lambda: db.execute('update lessons set human_edited = true where id = %s', (ids['weak'],))
    )
    rows = lessons.requalify(db, True)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(ids['weak'], 'skipped')]
    assert status_by_id(db, ids['weak']) == 'live'
    assert events(db, ids['weak']) == []


def test_requalify_skips_a_lesson_that_now_meets_the_bar(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = requalify_fixture(db)
    (extra,) = sessions_on(db, [('rq-late', '/home/ryan/code/x', 5)])
    _once_after_read(monkeypatch, lambda: seed_evidence(db, ids['weak'], [(extra, 'support')]))
    rows = lessons.requalify(db, True)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(ids['weak'], 'skipped')]
    assert status_by_id(db, ids['weak']) == 'live'
    assert events(db, ids['weak']) == []


def test_requalify_cli_lines_and_totals(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = requalify_fixture(db)
    before = snapshot(db)
    line = f'#{ids["weak"]} behavior [repo:x] W rule → candidate (1 session, 1 day)'
    code, out, _ = run(capsys, 'lessons', 'requalify')
    assert code == 0
    assert out.splitlines() == [line, 'would demote 1', 'kept 2 live']
    assert snapshot(db) == before
    code, out, _ = run(capsys, 'lessons', 'requalify', '--apply')
    assert code == 0
    assert out.splitlines() == [line, 'demoted 1', 'kept 2 live']
    code, out, _ = run(capsys, 'lessons', 'requalify', '--apply')
    assert code == 0
    assert out.splitlines() == ['demoted 0', 'kept 2 live']


def test_requalify_cli_cuts_the_rule_to_sixty_and_marks_skipped(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    eps = one_session(db, 3)
    lid = mk_lesson(db, 'r' * 100, scope=('repo', 'x'))
    seed_evidence(db, lid, [(e, 'support') for e in eps])
    _, out, _ = run(capsys, 'lessons', 'requalify')
    assert out.splitlines()[0] == f'#{lid} behavior [repo:x] {"r" * 60} → candidate (1 session, 1 day)'
    _once_after_read(monkeypatch, lambda: db.execute('update lessons set human_edited = true where id = %s', (lid,)))
    code, out, _ = run(capsys, 'lessons', 'requalify', '--apply')
    assert code == 0
    assert out.splitlines() == [f'#{lid} behavior [repo:x] {"r" * 60} → skipped (changed)', 'demoted 0', 'kept 1 live']


def test_requalify_skips_a_lesson_killed_between_read_and_write(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = requalify_fixture(db)
    _once_after_read(monkeypatch, lambda: lessons.kill(db, ids['weak'], 'nope'))
    rows = lessons.requalify(db, True)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(ids['weak'], 'skipped')]
    assert status_by_id(db, ids['weak']) == 'killed'
    assert [e[0] for e in events(db, ids['weak'])] == ['kill']


def test_requalify_writes_the_fresh_reason_when_support_lands_between_read_and_write(
    db: psycopg.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = requalify_fixture(db)
    (extra,) = sessions_on(db, [('rq-same-day', '/home/ryan/code/x', 0)])
    _once_after_read(monkeypatch, lambda: seed_evidence(db, ids['weak'], [(extra, 'support')]))
    rows = lessons.requalify(db, True)
    assert [(r.lesson_id, r.reason, r.outcome) for r in rows] == [(ids['weak'], '1 day', 'demote')]
    assert events(db, ids['weak']) == [('demote', None, '1 day')]


def test_demote_event_is_allowed(db: psycopg.Connection) -> None:
    lid = mk_lesson(db, 'R')
    db.execute("insert into lesson_events (lesson_id, action) values (%s, 'demote')", (lid,))


# --- LQ-04: judged evidence counts, and the judge gates promotion ---


def verdict(
    db: psycopg.Connection, lesson_id: int, episode: int, kind: str, *, everywhere: bool = False, why: str = 'w'
) -> None:
    db.execute(
        'update lesson_evidence set verdict = %s, everywhere = %s, why = %s, judged_at = now(), judge_model = %s'
        ' where lesson_id = %s and episode_id = %s',
        (kind, everywhere, why, 'm', lesson_id, episode),
    )


def verdict_of(db: psycopg.Connection, lesson_id: int) -> list[Any]:
    rows = db.execute(
        'select verdict from lesson_evidence where lesson_id = %s order by episode_id', (lesson_id,)
    ).fetchall()
    return [r[0] for r in rows]


def three_days(env: Env, prefix: str, cwd: str | None = X) -> list[int]:
    return sessions_on(env.db, [(f'{prefix}-1', cwd, 0), (f'{prefix}-2', cwd, 1), (f'{prefix}-3', cwd, 2)])


def test_a_rejected_row_is_not_counted_and_show_marks_judged_lines(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b, c = three_days(env, 'rj')
    lid = candidate(env, [a, b, c], REPO_X)
    assert lessons.qualifies(env.db, lid) is None
    verdict(env.db, lid, a, 'shown')
    verdict(env.db, lid, b, 'rejected', why='nope')
    assert lessons.qualifies(env.db, lid) == '2 episodes'
    assert lessons.sightings(env.db, lid) == lessons.Sightings(2, 2, 2, 1, 0, 1)
    _, out, _ = run(capsys, 'lessons', 'show', str(lid))
    lines = out.splitlines()
    assert lines[2] == 'sightings: 2 episodes, 2 sessions, 2 days, 1 repo, 0 contradicts, 1 rejected'
    assert lines[3] == 'not live yet: 2 episodes'
    shown = lines[lines.index('evidence:') + 1 :]
    assert [line.endswith(' ✓') for line in shown] == [True, False, False]
    assert shown[1].endswith(' ✗ nope')
    assert '✓' not in shown[2]
    assert '✗' not in shown[2]


def test_show_has_no_rejected_clause_when_none_is_rejected(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    a, b = one_session(env.db, 2)
    lid = candidate(env, [a, b], REPO_X)
    _, out, _ = run(capsys, 'lessons', 'show', str(lid))
    assert out.splitlines()[2] == 'sightings: 2 episodes, 1 session, 1 day, 1 repo, 0 contradicts'


def test_a_shown_row_and_a_null_row_both_count(env: Env) -> None:
    a, b, c = three_days(env, 'cn')
    lid = candidate(env, [a, b, c], REPO_X)
    verdict(env.db, lid, a, 'shown')
    assert lessons.qualifies(env.db, lid) is None
    assert lessons.sightings(env.db, lid).rejected == 0


def test_a_global_lesson_in_one_repo_qualifies_on_a_shown_everywhere_row(env: Env) -> None:
    a, b, c = three_days(env, 'ev')
    lid = candidate(env, [a, b, c])
    assert lessons.qualifies(env.db, lid) == '1 repo'
    verdict(env.db, lid, b, 'shown', everywhere=True)
    assert lessons.qualifies(env.db, lid) is None


def test_everywhere_on_a_rejected_row_does_not_count(env: Env) -> None:
    a, b, c = three_days(env, 'er')
    lid = candidate(env, [a, b, c])
    verdict(env.db, lid, a, 'shown')
    verdict(env.db, lid, b, 'shown')
    verdict(env.db, lid, c, 'rejected', everywhere=True)
    assert lessons.qualifies(env.db, lid) == '2 episodes, 1 repo'


def test_apply_without_promote_adds_evidence_and_never_promotes(env: Env) -> None:
    a, b, c = three_days(env, 'np')
    lid = candidate(env, [a, b], REPO_X)
    env.llm.replies['merge'] = merge('reinforce', lid)
    got = lessons.apply(env.db, env.chat, env.embedder, EMBED_MODEL, refl(c), promote=False)
    assert got == lessons.Applied('reinforce', lid, 'candidate')
    assert evidence(env.db, lid) == [(a, 'support'), (b, 'support'), (c, 'support')]
    assert [e[0] for e in events(env.db, lid)] == ['reinforce']
    assert lessons.qualifies(env.db, lid) is None
    assert status_of(env, lid) == 'candidate'


def test_ready_lists_what_the_judge_could_promote(env: Env) -> None:
    a1, a2, a3 = three_days(env, 'ra')
    one_repo_global = candidate(env, [a1, a2, a3])  # the judge may still find an "everywhere"
    b1, b2, b3 = three_days(env, 'rb', '/home/ryan/code/y')
    at_bar = candidate(env, [b1, b2, b3], ('repo', 'y'))
    short = candidate(env, one_session(env.db, 3, cwd='/home/ryan/code/z'), ('global', None))
    d1, d2, d3 = three_days(env, 'rd', '/home/ryan/code/w')
    edited = candidate(env, [d1, d2, d3], ('repo', 'w'))
    env.db.execute('update lessons set human_edited = true where id = %s', (edited,))
    live = mk_lesson(env.db, 'live rule', scope=('repo', 'w'))
    seed_evidence(env.db, live, [(d1, 'support'), (d2, 'support'), (d3, 'support')])
    two_only = mk_lesson(env.db, 'two only', scope=('repo', 'w'), status='candidate')
    seed_evidence(env.db, two_only, [(d1, 'support'), (d2, 'support')])
    assert lessons.ready(env.db) == [one_repo_global, at_bar]
    assert short not in lessons.ready(env.db)
    for e in (a1, a2, a3):
        verdict(env.db, one_repo_global, e, 'shown')
    assert lessons.ready(env.db) == [at_bar]
    verdict(env.db, one_repo_global, a2, 'shown', everywhere=True)
    assert lessons.ready(env.db) == [one_repo_global, at_bar]


def test_promote_judged_promotes_when_every_row_is_shown(env: Env) -> None:
    a, b, c = three_days(env, 'pj')
    lid = candidate(env, [a, b, c], REPO_X)
    assert lessons.promote_judged(env.db, env.chat, lid, model=MODEL) == 'promoted'
    assert status_of(env, lid) == 'live'
    assert verdict_of(env.db, lid) == ['shown', 'shown', 'shown']
    assert events(env.db, lid) == [('promote', None, 'judged')]
    assert env.llm.names() == ['judge'] * 3


def test_promote_judged_holds_when_a_rejection_drops_it_below_the_bar(env: Env) -> None:
    a, b, c = three_days(env, 'ph')
    lid = candidate(env, [a, b, c], REPO_X)
    env.llm.replies['judge'] = [
        {'contains': 'ask ph-2', 'reply': {'shows': False, 'says_everywhere': False, 'why': 'no'}},
        {'reply': {'shows': True, 'says_everywhere': False, 'why': 'yes'}},
    ]
    assert lessons.promote_judged(env.db, env.chat, lid, model=MODEL) == 'held: 2 episodes'
    assert status_of(env, lid) == 'candidate'
    assert verdict_of(env.db, lid) == ['shown', 'rejected', 'shown']
    assert events(env.db, lid) == [('hold', None, '2 episodes')]


def test_promote_judged_skips_a_lesson_hand_edited_after_the_judge(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    a, b, c = three_days(env, 'ps')
    lid = candidate(env, [a, b, c], REPO_X)
    real = judge.judge_lesson

    def wrapper(conn: psycopg.Connection, chat: Any, lesson_id: int, **kw: Any) -> Any:
        got = real(conn, chat, lesson_id, **kw)
        conn.execute('update lessons set human_edited = true where id = %s', (lesson_id,))
        return got

    monkeypatch.setattr(judge, 'judge_lesson', wrapper)
    assert lessons.promote_judged(env.db, env.chat, lid, model=MODEL) == 'skipped'
    assert status_of(env, lid) == 'candidate'
    assert events(env.db, lid) == []


def test_promote_judged_does_not_catch_an_llm_error(env: Env) -> None:
    a, b, c = three_days(env, 'pe')
    lid = candidate(env, [a, b, c], REPO_X)
    env.llm.fail_from = 1
    with pytest.raises(llm.LLMError):
        lessons.promote_judged(env.db, env.chat, lid, model=MODEL)
    assert status_of(env, lid) == 'candidate'


def test_requalify_with_a_chat_needs_a_model(env: Env) -> None:
    with pytest.raises(ValueError, match='model'):
        lessons.requalify(env.db, False, chat=env.chat)


def live_with_rows(env: Env, rule: str, prefix: str) -> int:
    lid = mk_lesson(env.db, rule, scope=REPO_X)
    seed_evidence(env.db, lid, [(e, 'support') for e in three_days(env, prefix)])
    return lid


def reject_third(prefix: str) -> list[dict[str, Any]]:
    return [
        {'contains': f'ask {prefix}-3', 'reply': {'shows': False, 'says_everywhere': False, 'why': 'no'}},
        {'reply': {'shows': True, 'says_everywhere': False, 'why': 'yes'}},
    ]


def test_requalify_with_a_chat_judges_live_lessons_and_lists_a_rejected_third_row(env: Env) -> None:
    lid = live_with_rows(env, 'W rule', 'rq')
    env.llm.replies['judge'] = reject_third('rq')
    assert lessons.requalify(env.db, False) == []  # no chat: as before
    assert env.llm.requests == []
    rows = lessons.requalify(env.db, False, chat=env.chat, model=MODEL)
    assert [(r.lesson_id, r.reason, r.outcome) for r in rows] == [(lid, '2 episodes', 'demote')]
    assert verdict_of(env.db, lid) == ['shown', 'shown', 'rejected']
    assert status_by_id(env.db, lid) == 'live'
    rows = lessons.requalify(env.db, True, chat=env.chat, model=MODEL)
    assert [(r.lesson_id, r.outcome) for r in rows] == [(lid, 'demote')]
    assert status_by_id(env.db, lid) == 'candidate'
    assert events(env.db, lid) == [('demote', None, '2 episodes')]
    assert env.llm.names() == ['judge'] * 3  # the second run found nothing unjudged


def test_the_requalify_dry_run_with_a_chat_writes_only_verdicts(env: Env) -> None:
    lid = live_with_rows(env, 'W rule', 'rd')
    env.llm.replies['judge'] = {'shows': False, 'says_everywhere': False, 'why': 'no'}
    before = snapshot(env.db)
    rows = lessons.requalify(env.db, False, chat=env.chat, model=MODEL)
    assert [r.lesson_id for r in rows] == [lid]
    after = snapshot(env.db)
    assert (after[0], after[2]) == (before[0], before[2])
    assert after[1] != before[1]
    assert verdict_of(env.db, lid) == ['rejected'] * 3


def test_requalify_with_a_chat_judges_only_live_lessons_not_hand_edited(env: Env) -> None:
    ok = live_with_rows(env, 'O rule', 'ro')
    eps = three_days(env, 'ro2')
    edited = mk_lesson(env.db, 'E rule', scope=REPO_X, edited=True)
    seed_evidence(env.db, edited, [(e, 'support') for e in eps])
    cand = candidate(env, eps, REPO_X)
    assert lessons.requalify(env.db, True, chat=env.chat, model=MODEL) == []
    assert verdict_of(env.db, ok) == ['shown'] * 3
    assert verdict_of(env.db, edited) == [None] * 3
    assert verdict_of(env.db, cand) == [None] * 3


def point_at(env: Env, cli_env: CliEnv, text: str = 'judge = true\n') -> None:
    cli_env.config.write_text(text + f'llm_url = "{env.llm.url}"\nllm_model = "{MODEL}"\n')


def test_requalify_cli_judges_first_when_the_judge_is_on(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    lid = live_with_rows(env, 'W rule', 'rc')
    env.llm.replies['judge'] = reject_third('rc')
    point_at(env, cli_env)
    code, out, _ = run(capsys, 'lessons', 'requalify')
    assert code == 0
    assert out.splitlines() == [
        f'#{lid} behavior [repo:x] W rule → candidate (2 episodes)',
        'would demote 1',
        'kept 0 live',
    ]
    assert verdict_of(env.db, lid) == ['shown', 'shown', 'rejected']
    assert status_by_id(env.db, lid) == 'live'


def test_requalify_cli_without_the_judge_sends_nothing(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    live_with_rows(env, 'W rule', 'rn')
    point_at(env, cli_env, 'judge = false\n')
    code, out, _ = run(capsys, 'lessons', 'requalify')
    assert code == 0
    assert out.splitlines() == ['would demote 0', 'kept 1 live']
    assert env.llm.requests == []


def test_requalify_cli_with_the_judge_on_and_no_llm_writes_nothing(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    live_with_rows(env, 'W rule', 'rl')
    cli_env.config.write_text('judge = true\n')
    before = snapshot(env.db)
    code, out, err = run(capsys, 'lessons', 'requalify', '--apply')
    assert (code, out) == (1, '')
    assert err == 'bdongle lessons: judge is on but llm_url and llm_model are not configured\n'
    assert snapshot(env.db) == before
    assert env.llm.requests == []


def test_requalify_cli_llm_error_keeps_the_verdicts_already_written(
    env: Env, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    first = live_with_rows(env, 'FIRST rule', 'rf')
    second = mk_lesson(env.db, 'BOOM rule', scope=REPO_X)
    seed_evidence(env.db, second, [(e, 'support') for e in three_days(env, 'rf2')])
    env.llm.fail_when = 'BOOM rule'
    point_at(env, cli_env)
    code, out, err = run(capsys, 'lessons', 'requalify', '--apply')
    assert (code, out) == (1, '')
    assert err == 'bdongle lessons: HTTP 500\n'
    assert verdict_of(env.db, first) == ['shown'] * 3
    assert verdict_of(env.db, second) == [None] * 3
    assert status_by_id(env.db, first) == 'live'
