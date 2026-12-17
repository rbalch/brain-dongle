"""CR-10 acceptance through the CLI, isolated schemas, and loopback model services."""

import json
import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, LiteralString

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle import decision_policy
from brain_dongle.cli import main
from brain_dongle.commands import dream as dream_command
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_dream import NOW, UNTIL, Env, build, configure, filed, queue_remembered
from tests.test_lessons import mk_lesson
from tests.test_reflect import seed

SCORE = ['decisions', 'score', '--kind', 'screen', '--set', 'gold', '--misses']
COMPARE = ['decisions', 'compare', '--kind', 'screen', '--models', 'inkling,systemone', '--set', 'gold']
DREAM = ['dream', '--concurrency', '1']
LABELS = ('pushback', 'remember', 'none')


@dataclass
class Services:
    db: psycopg.Connection
    inkling: Env
    decision: FakeSystemOne
    config: CliEnv

    def add_opt_in(self) -> None:
        with self.config.config.open('a') as stream:
            stream.write('decision_screen = true\n')


@pytest.fixture
def services(db: psycopg.Connection, cli_env: CliEnv, monkeypatch: pytest.MonkeyPatch) -> Iterator[Services]:
    monkeypatch.setattr(dream_command, 'now', lambda: NOW)
    inkling = build(db, replies={})
    configure(inkling, cli_env)
    decision = FakeSystemOne()
    decision.reply = lambda body: reply('none')
    decision.start()
    with cli_env.config.open('a') as stream:
        stream.write(f'decision_url = "{decision.url}"\ndecision_model = "synthetic-model"\n')
    try:
        yield Services(db, inkling, decision, cli_env)
    finally:
        decision.stop()
        inkling.stop()


def reply(choice: str, confidence: float = 0.95) -> dict[str, Any]:
    probabilities = {key: confidence if key == choice else (1 - confidence) / 2 for key in LABELS}
    return {
        'model': 'synthetic-model',
        'answers': {'screen': {'type': 'choice', 'choice': choice, 'probabilities': probabilities}},
    }


def policy(services: Services, threshold: float | None = 0.8, *, deadline: float = 2) -> str:
    draft = {
        **decision_policy.STOCK_DRAFT,
        'thresholds': {} if threshold is None else {'screen': threshold},
        'deadline_seconds': deadline,
    }
    row = services.db.execute(
        'insert into decision_policies (version, questions, draft) values (%s, %s, %s) returning id',
        ('synthetic-edited', Jsonb(draft['approval']), Jsonb(draft)),
    ).fetchone()
    assert row is not None
    return str(row[0])


def label(db: psycopg.Connection, episode_id: int, expected: str) -> None:
    durable = expected != 'none'
    db.execute(
        'insert into gold_labels (episode_id, is_correction, pushback, lesson, kind) values (%s, %s, %s, %s, %s)',
        (
            episode_id,
            durable,
            expected == 'pushback',
            'Use make check.' if durable else None,
            'workflow' if durable else None,
        ),
    )


def gold(services: Services) -> tuple[int, int, int]:
    db = services.db
    pushback, remember, none = seed(
        db, ['PUSHBACK_CASE', 'REMEMBER_CASE', 'NONE_CASE'], ['final a', 'final b', 'final c']
    )
    for episode, expected in zip((pushback, remember, none), LABELS, strict=True):
        label(db, episode, expected)
    label(db, 999, 'pushback')
    services.inkling.llm.replies['screen'] = [
        {'contains': '<ask>\nPUSHBACK_CASE', 'reply': {'signal': 'pushback', 'why': 'synthetic'}},
        {'contains': '<ask>\nREMEMBER_CASE', 'reply': {'signal': 'remember', 'why': 'synthetic'}},
    ]
    services.decision.reply = lambda body: reply(
        'remember' if '<ask>\nREMEMBER_CASE' in json.dumps(body['state']).replace('\\n', '\n') else 'none'
    )
    return pushback, remember, none


def evaluate(id_: str) -> None:
    assert main([*SCORE, '--policy', id_]) == 0


def enable(id_: str, monkeypatch: pytest.MonkeyPatch, answer: str = 'yes') -> int:
    monkeypatch.setattr('builtins.input', lambda prompt: answer)
    return main(['decisions', 'screen', 'enable', '--policy', id_])


def prepare_night(services: Services, monkeypatch: pytest.MonkeyPatch, *, deadline: float = 2) -> int:
    services.add_opt_in()
    episode = seed(services.db, ['night fixture'])[0]
    label(services.db, episode, 'none')
    id_ = policy(services, deadline=deadline)
    evaluate(id_)
    assert enable(id_, monkeypatch) == 0
    services.decision.requests.clear()
    services.inkling.llm.requests.clear()
    return episode


def count(db: psycopg.Connection, query: LiteralString) -> int:
    row = db.execute(query).fetchone()
    assert row is not None
    return row[0]


def test_gold_comparison_has_no_production_side_effects(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    db = services.db
    pushback, _, _ = gold(services)
    protected = mk_lesson(db, 'A protected lesson.')
    labels_before = db.execute('select * from gold_labels order by episode_id').fetchall()
    lessons_before = db.execute('select * from lessons where id = %s', (protected,)).fetchall()
    assert main(COMPARE) == 0
    out = capsys.readouterr().out
    assert 'missing 1' in out
    assert 'disagreements 1' in out
    assert f'{pushback}: expected pushback' in out
    assert 'durable recall 1/2' in out
    assert 'pushback recall 0/1' in out
    assert 'durable recall 2/2' in out
    assert 'pushback recall 1/1' in out
    assert services.inkling.llm.names() == ['screen'] * 3
    assert len(services.decision.requests) == 3
    for inkling, (_, _, decision) in zip(services.inkling.llm.requests, services.decision.requests, strict=True):
        assert decision['state'] == inkling['messages'][1]['content']
    assert db.execute('select * from gold_labels order by episode_id').fetchall() == labels_before
    assert db.execute('select * from lessons where id = %s', (protected,)).fetchall() == lessons_before
    for table in ('reflections', 'dream_runs', 'reflect_failures', 'reflector_scores'):
        assert count(db, f'select count(*) from {table}') == 0
    assert count(db, 'select count(*) from decision_predictions where policy_id is not null') == 6


def test_unknown_is_not_a_disagreement(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    gold(services)
    services.decision.reply = lambda body: {'model': 'wrong-model'}
    assert main(COMPARE) == 0
    out = capsys.readouterr().out
    assert 'unknown 3' in out
    assert 'missing 1' in out
    assert 'disagreements 0' in out


def test_unscored_policy_cannot_activate(
    services: Services, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    services.add_opt_in()
    assert enable(policy(services), monkeypatch) == 1
    assert 'requires a scored screen policy' in capsys.readouterr().err


def test_threshold_free_policy_cannot_activate(
    services: Services, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    services.add_opt_in()
    gold(services)
    id_ = policy(services, None)
    evaluate(id_)
    assert enable(id_, monkeypatch) == 1
    assert 'requires an explicit screen threshold' in capsys.readouterr().err


def test_declined_policy_cannot_activate(
    services: Services, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    services.add_opt_in()
    episode = seed(services.db, ['declined'])[0]
    label(services.db, episode, 'none')
    id_ = policy(services)
    evaluate(id_)
    services.decision.requests.clear()
    assert enable(id_, monkeypatch, 'no') == 0
    assert 'Change canceled.' in capsys.readouterr().out
    assert main(DREAM) == 0
    assert services.decision.requests == []
    assert services.inkling.llm.names() == ['screen']


def test_config_off_uses_inkling_even_after_confirmed_enable(
    services: Services, monkeypatch: pytest.MonkeyPatch
) -> None:
    episode = seed(services.db, ['off'])[0]
    label(services.db, episode, 'none')
    id_ = policy(services)
    evaluate(id_)
    assert enable(id_, monkeypatch) == 0
    services.decision.requests.clear()
    assert main(DREAM) == 0
    assert services.decision.requests == []
    assert services.inkling.llm.names() == ['screen']


@pytest.mark.parametrize(
    ('choice', 'confidence', 'inkling_calls'),
    [
        ('none', 0.95, []),
        ('none', 0.8, []),
        ('none', 0.7999, ['screen']),
        ('pushback', 0.95, ['screen']),
        ('remember', 0.95, ['screen']),
    ],
    ids=['confident-none', 'at-threshold', 'below-threshold', 'pushback', 'remember'],
)
def test_only_confident_none_skips_inkling(
    services: Services, monkeypatch: pytest.MonkeyPatch, choice: str, confidence: float, inkling_calls: list[str]
) -> None:
    prepare_night(services, monkeypatch)
    services.decision.reply = lambda body: reply(choice, confidence)
    assert main(DREAM) == 0
    assert len(services.decision.requests) == 1
    assert services.inkling.llm.names() == inkling_calls
    assert count(services.db, "select count(*) from decision_predictions where route = 'skip'") == int(
        not inkling_calls
    )


def test_explicit_remember_queue_keeps_inkling_work(services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_night(services, monkeypatch)
    queue_remembered(services.db)
    assert main([*DREAM, '--limit', '0']) == 0
    assert services.decision.requests == []
    assert services.inkling.llm.names() == ['remember']
    assert filed(services.db)[0][1] is True


@pytest.mark.parametrize('failure', ['invalid', 'timeout', 'oversized'])
def test_failed_systemone_screen_falls_back(services: Services, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    episode = prepare_night(services, monkeypatch, deadline=0.3 if failure == 'timeout' else 2)
    if failure == 'timeout':
        services.decision.stall = True
    elif failure == 'invalid':
        services.decision.reply = lambda body: {'model': 'wrong-model'}
    else:
        services.db.execute('update episodes set ask_text = %s where id = %s', ('unit ' * 33_000 + 'SIZE_END', episode))
        services.decision.errors['POST'] = (413, b'synthetic request exceeds service limit')
    assert main(DREAM) == 0
    assert len(services.decision.requests) == 1
    if failure == 'oversized':
        assert 'SIZE_END' in json.dumps(services.decision.requests[0][2]['state'])
    assert services.inkling.llm.names() == ['screen']
    assert count(services.db, "select count(*) from decision_predictions where route = 'skip'") == 0


def test_dream_twice_and_disable(services: Services, monkeypatch: pytest.MonkeyPatch) -> None:
    db = services.db
    prepare_night(services, monkeypatch)
    protected = mk_lesson(db, 'A protected lesson.')
    labels_before = db.execute('select * from gold_labels order by episode_id').fetchall()
    lessons_before = db.execute('select * from lessons where id = %s', (protected,)).fetchall()
    assert main(DREAM) == 0
    assert main(DREAM) == 0
    assert len(services.decision.requests) == 1
    assert services.inkling.llm.names() == []
    assert db.execute('select reflected from dream_runs order by id').fetchall() == [(1,), (0,)]
    assert db.execute('select * from gold_labels order by episode_id').fetchall() == labels_before
    assert db.execute('select * from lessons where id = %s', (protected,)).fetchall() == lessons_before
    assert count(db, "select count(*) from decision_predictions where route = 'skip'") == 1
    assert main(['decisions', 'screen', 'disable']) == 0
    seed(db, ['after disabling'], sid='new-night')
    assert main(DREAM) == 0
    assert len(services.decision.requests) == 1
    assert services.inkling.llm.names() == ['screen']
    assert db.execute('select reflected from dream_runs order by id').fetchall() == [(1,), (0,), (1,)]


@pytest.mark.parametrize('busy', [True, False], ids=['busy-until-expiry', 'expired'])
def test_closed_window_starts_no_screen(services: Services, monkeypatch: pytest.MonkeyPatch, busy: bool) -> None:
    prepare_night(services, monkeypatch)
    services.inkling.llm.running = int(busy)
    clock = iter([NOW, NOW if busy else UNTIL, UNTIL + timedelta(seconds=1)])
    monkeypatch.setattr(dream_command, 'next_occurrence', lambda *args: UNTIL)
    monkeypatch.setattr(dream_command, 'now', lambda: next(clock, UNTIL))
    monkeypatch.setattr(dream_command, 'sleep', lambda _: None)
    assert main([*DREAM, '--until', '13:00']) == 0
    assert services.decision.requests == []
    assert services.inkling.llm.names() == []


def test_walkthrough(services: Services) -> None:
    pushback, _, _ = gold(services)
    services.add_opt_in()
    id_ = policy(services)

    def command(*args: str, answer: str = '') -> str:
        result = subprocess.run(
            ['bdongle', *args],
            env=os.environ.copy(),
            input=answer,
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        print(result.stdout, end='')
        assert result.returncode == 0, result.stderr
        return result.stdout

    comparison = command(*COMPARE, '--policy', id_)
    assert 'inkling' in comparison and 'systemone' in comparison
    assert f'{pushback}: expected pushback' in comparison
    assert 'durable recall 1/2' in comparison
    command(*SCORE, '--policy', id_)
    command('decisions', 'screen', 'enable', '--policy', id_, answer='yes\n')
    out = command(*DREAM, '--limit', '1')
    assert 'confident skips 1' in out
    assert count(services.db, "select count(*) from decision_predictions where route = 'skip'") == 1
