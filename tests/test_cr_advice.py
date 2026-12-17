"""CR-11 through dream and decision review, with isolated data and loopback models."""

import json
from typing import Any

import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from brain_dongle import decision_policy, reflect
from brain_dongle.cli import main
from brain_dongle.commands import dream as dream_command
from tests.fakesystemone import answers_for
from tests.test_cr_screen import DREAM, Services
from tests.test_cr_screen import services as screen_services
from tests.test_judge import evidence
from tests.test_lessons import merge, mk_lesson, refl, sessions_on
from tests.test_reflect import seed

services = screen_services

RULE = 'Run the unit suite before each merge.'
OTHER = 'Run the complete check suite before each merge.'
PRIVATE = 'UNRELATED_CLIENT_INTERNAL_FIXTURE'
CHOICES = {
    'same': ('Run unit tests before merging.', 'reinforce'),
    'narrower': ('Run the unit suite before a merge to develop.', 'narrow'),
    'exception': ('Skip the unit suite for documentation-only merges.', 'narrow'),
    'contradiction': ('Merge without running the unit suite.', 'replace'),
    'unrelated': ('Use spaces for indentation.', 'new'),
}


def activate(services: Services, enabled: bool) -> None:
    draft = {**decision_policy.STOCK_DRAFT, 'advice': enabled, 'deadline_seconds': 0.2}
    db = services.db
    policy = db.execute(
        'insert into decision_policies (version, questions, draft) values (%s, %s, %s) returning id',
        ('synthetic-advice', Jsonb(draft['approval']), Jsonb(draft)),
    ).fetchone()
    cohort = db.execute(
        "insert into decision_cohorts (name, kind, cases) values ('synthetic', 'approval', '[]') returning id"
    ).fetchone()
    assert policy is not None and cohort is not None
    run = db.execute(
        'insert into decision_runs (cohort_id, policy_id, model, profile, questions, completed_at)'
        " values (%s, %s, 'synthetic-model', 'policy', '{}', now()) returning id",
        (cohort[0], policy[0]),
    ).fetchone()
    assert run is not None
    db.execute(
        "insert into decision_policy_activations (policy_id, run_id, action) values (%s, %s, 'activate')",
        (policy[0], run[0]),
    )


def script(services: Services, *, relation: str, contradict: bool = False, by_id: dict[int, str] | None = None) -> None:
    def reply(body: dict[str, Any]) -> dict[str, Any]:
        result = answers_for(body)
        for name, answer in result['answers'].items():
            if name.startswith('relationship:'):
                nearby_id = int(name.partition(':')[2])
                choice = (by_id or {}).get(nearby_id, relation)
                answer.update(
                    choice=choice, probabilities={key: float(key == choice) for key in answer['probabilities']}
                )
            elif name in ('support', 'contradiction'):
                yes = float(contradict == (name == 'contradiction'))
                answer.update(noul=yes, probabilities={'yes': yes, 'no': 1 - yes})
        return result

    services.decision.reply = reply


def propose(services: Services, rule: str) -> int:
    (episode_id,) = seed(services.db, ['Please apply this synthetic rule: ' + rule], sid='subject')
    reflect.save(services.db, refl(episode_id, rule, kind='decision', scope=('repo', 'x')))
    return episode_id


def run_dream() -> None:
    assert main([*DREAM, '--limit', '0']) == 0


def read_cli(capsys: pytest.CaptureFixture[str], *args: str) -> Any:
    capsys.readouterr()
    assert main(['decisions', *args, '--json']) == 0
    return json.loads(capsys.readouterr().out)


def judge_seed(services: Services) -> int:
    with services.config.config.open('a') as stream:
        stream.write('judge = true\n')
    db = services.db
    two = sessions_on(db, [('first', '/home/ryan/code/x', 0), ('second', '/home/ryan/code/x', 1)])
    old = mk_lesson(db, RULE, scope=('repo', 'x'), status='candidate')
    for episode in two:
        evidence(db, old, episode)
    db.execute("update lesson_evidence set verdict = 'shown' where lesson_id = %s", (old,))
    services.inkling.llm.replies['judge'] = {'shows': True, 'says_everywhere': False, 'why': 'synthetic evidence'}
    return old


def sample(services: Services, enabled: bool = True) -> tuple[int, int, int]:
    activate(services, enabled)
    old = judge_seed(services)
    nearby = mk_lesson(services.db, OTHER)
    episode = propose(services, RULE)
    script(services, relation='same', contradict=True, by_id={nearby: 'narrower'})
    services.inkling.llm.replies['merge'] = merge('reinforce', old)
    return old, nearby, episode


def test_walkthrough(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    old, nearby, episode = sample(services)
    run_dream()
    evidence_cases = read_cli(capsys, 'review', '--queue', 'evidence')
    assert len(evidence_cases) == 1
    case = evidence_cases[0]
    assert (case['actual'], case['prediction'], case['lesson_id'], case['episode_id']) == (
        'shown',
        'contradiction',
        old,
        episode,
    )
    merge_cases = read_cli(capsys, 'review', '--queue', 'merges')
    assert len(merge_cases) == 1
    case = merge_cases[0]
    assert (case['actual'], case['prediction'], case['lesson_id'], case['nearby_lesson_id']) == (
        'reinforce',
        'narrower',
        old,
        nearby,
    )
    detail = read_cli(capsys, 'show', str(case['id']))
    assert detail['evidence']['proposed_rule'] == RULE
    assert detail['evidence']['episode_id'] == episode
    assert detail['policy_version'] == 'synthetic-advice'
    assert detail['model'] == 'synthetic-model'
    assert set(detail['evidence']['nearby_lesson_ids']) == {old, nearby}
    actual = services.db.execute(
        'select e.verdict, l.status from lesson_evidence e join lessons l on l.id = e.lesson_id'
        ' where e.episode_id = %s and l.id = %s',
        (episode, old),
    ).fetchone()
    assert actual == ('shown', 'live')
    with capsys.disabled():
        print(
            f'Evidence disagreement: judge {evidence_cases[0]["actual"]}, System One {evidence_cases[0]["prediction"]}'
        )
        print(f'Merge disagreement: {case["actual"]} lesson {old}, System One {case["prediction"]} for lesson {nearby}')
        print(f'Authoritative verdict and status unchanged: {actual[0]}, {actual[1]}')


@pytest.mark.parametrize('relationship', CHOICES)
def test_known_relationships_match_the_merge(
    relationship: str, services: Services, capsys: pytest.CaptureFixture[str]
) -> None:
    activate(services, True)
    rule, action = CHOICES[relationship]
    old = mk_lesson(
        services.db,
        RULE,
        kind='behavior' if action != 'replace' else 'decision',
        scope=('global', None) if action != 'replace' else ('repo', 'x'),
    )
    if action == 'replace':
        (origin,) = seed(services.db, ['Synthetic origin'], sid='origin')
        evidence(services.db, old, origin)
    episode = propose(services, rule)
    script(services, relation=relationship)
    services.inkling.llm.replies['merge'] = merge(
        action, old if action != 'new' else None, ('repo', 'x') if action == 'narrow' else None
    )
    run_dream()
    assert read_cli(capsys, 'review', '--queue', 'merges') == []
    [case] = read_cli(capsys, 'list', '--kind', 'merges')
    detail = case['evidence']
    assert (detail['episode_id'], detail['nearby_lesson_id']) == (episode, old)
    assert (detail['prediction'], detail['actual'], detail['comparison']) == (relationship, action, 'match')
    if action in ('new', 'narrow', 'replace'):
        assert detail['result_lesson_id'] != old


def test_matching_judge_stays_out_of_queue(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    sample(services)
    script(services, relation='same')
    run_dream()
    assert read_cli(capsys, 'review', '--queue', 'evidence') == []
    [case] = read_cli(capsys, 'list', '--kind', 'evidence')
    assert (case['evidence']['actual'], case['evidence']['comparison']) == ('shown', 'match')


def test_missing_judge_is_unknown(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    activate(services, True)
    episode = propose(services, RULE)
    run_dream()
    [case] = read_cli(capsys, 'list', '--kind', 'evidence')
    assert case['evidence']['episode_id'] == episode
    assert (case['evidence']['actual'], case['evidence']['comparison']) == ('unknown', 'unknown')
    assert read_cli(capsys, 'review', '--queue', 'evidence') == []
    [request] = services.decision.requests
    assert {'support', 'contradiction', 'attribution', 'scope'} <= request[2]['questions'].keys()


@pytest.mark.parametrize('guard', ['unknown_scope', 'killed', 'human_edit', 'unrelated_client'])
def test_unsafe_neighbor_stays_out_of_advice(
    guard: str, services: Services, capsys: pytest.CaptureFixture[str]
) -> None:
    activate(services, True)
    scope = (
        ('repo', 'x')
        if guard == 'unknown_scope'
        else ('repo', 'client-y')
        if guard == 'unrelated_client'
        else ('global', None)
    )
    old = mk_lesson(
        services.db,
        PRIVATE,
        scope=scope,
        status='killed' if guard == 'killed' else 'live',
        edited=guard == 'human_edit',
    )
    if guard == 'unrelated_client':
        (origin,) = seed(services.db, [PRIVATE], sid='private', cwd='/home/ryan/company/client-y')
        evidence(services.db, old, origin)
    propose(services, RULE)
    services.inkling.llm.replies['merge'] = merge('reinforce', old)
    run_dream()
    assert services.decision.requests
    assert PRIVATE not in json.dumps(services.decision.requests)
    assert all(f'relationship:{old}' not in request[2]['questions'] for request in services.decision.requests)
    assert read_cli(capsys, 'review', '--queue', 'merges') == []
    [case] = read_cli(capsys, 'list', '--kind', 'merges')
    assert case['evidence']['comparison'] == 'unknown'
    detail = read_cli(capsys, 'show', str(case['id']))
    assert PRIVATE not in json.dumps(detail)
    assert detail['evidence']['nearby_lesson_ids'] == []


def production(services: Services) -> tuple[list[tuple[Any, ...]], ...]:
    return (
        services.db.execute("select to_jsonb(t) - 'created_at' - 'updated_at' from lessons t order by id").fetchall(),
        services.db.execute(
            "select to_jsonb(t) - 'created_at' - 'judged_at' from lesson_evidence t order by lesson_id, episode_id"
        ).fetchall(),
        services.db.execute("select to_jsonb(t) - 'at' from lesson_events t order by id").fetchall(),
    )


@pytest.mark.parametrize('failure', [None, 'timeout', 'malformed'])
def test_advice_leaves_authoritative_rows_alone(
    failure: str | None,
    services: Services,
    _truncate_all: sql.Composed,
    capsys: pytest.CaptureFixture[str],
) -> None:
    sample(services, False)
    run_dream()
    expected = production(services)
    names = services.inkling.llm.names()
    assert services.decision.requests == []
    assert read_cli(capsys, 'list', '--kind', 'evidence') == []
    services.db.execute(_truncate_all)
    services.inkling.llm.requests.clear()
    services.config.config.write_text(services.config.config.read_text().replace('judge = true\n', ''))
    sample(services)
    if failure == 'timeout':
        services.decision.stall = True
    elif failure == 'malformed':
        services.decision.reply = lambda _: {'model': 'synthetic-model', 'answers': {}}
    run_dream()
    assert production(services) == expected
    assert services.inkling.llm.names() == names
    assert services.decision.requests
    if failure:
        assert read_cli(capsys, 'review', '--queue', 'evidence') == []
        assert read_cli(capsys, 'review', '--queue', 'merges') == []


def test_repeat_and_human_label(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    sample(services)
    run_dream()
    before = [read_cli(capsys, 'list', '--kind', kind) for kind in ('evidence', 'merges')]
    calls = list(services.decision.requests)
    run_dream()
    assert services.decision.requests == calls
    assert [read_cli(capsys, 'list', '--kind', kind) for kind in ('evidence', 'merges')] == before
    [case] = read_cli(capsys, 'review', '--queue', 'evidence')
    case_id = str(case['id'])
    authoritative = production(services)
    assert main(['decisions', 'label', case_id, '--answer', 'contradiction']) == 0
    assert main(['decisions', 'label', case_id, '--answer', 'support']) == 0
    history = read_cli(capsys, 'show', case_id, '--history')
    assert [label['answer'] for label in history['labels']] == ['contradiction', 'support']
    assert history['labels'][1]['prior_id'] == history['labels'][0]['id']
    assert production(services) == authoritative


def test_pending_merge_uses_the_original_rule(
    services: Services, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    activate(services, True)
    old = mk_lesson(services.db, OTHER)
    episode = propose(services, RULE)
    script(services, relation='narrower')
    services.inkling.llm.replies['merge'] = merge('reinforce', old)
    monkeypatch.setattr(dream_command, 'next_occurrence', lambda start, *_: start)
    assert main([*DREAM, '--limit', '0', '--until', '07:00']) == 0
    assert services.decision.requests == []
    assert read_cli(capsys, 'list', '--kind', 'merges') == []
    services.db.execute('update lessons set rule = %s where id = %s', (PRIVATE, old))

    run_dream()

    [request] = services.decision.requests
    assert request[2]['state']['nearby'][0]['rule'] == OTHER
    [case] = read_cli(capsys, 'review', '--queue', 'merges')
    detail = read_cli(capsys, 'show', str(case['id']))['evidence']
    assert detail['episode_id'] == episode
    assert detail['nearby_rule'] == OTHER
    assert PRIVATE not in json.dumps(detail)


def test_same_project_path_on_another_host_is_unknown(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    activate(services, True)
    old = mk_lesson(services.db, PRIVATE, scope=('repo', 'x'))
    (origin,) = seed(services.db, [PRIVATE], sid='different-host')
    services.db.execute("update sessions set host = 'other-host' where source_session_id = 'different-host'")
    evidence(services.db, old, origin)
    propose(services, RULE)
    services.inkling.llm.replies['merge'] = merge('reinforce', old)
    run_dream()
    assert services.decision.requests
    assert PRIVATE not in json.dumps(services.decision.requests)
    [case] = read_cli(capsys, 'list', '--kind', 'merges')
    assert case['evidence']['nearby_lesson_ids'] == []
    assert case['evidence']['comparison'] == 'unknown'


def test_advisory_labels_are_private(services: Services, capsys: pytest.CaptureFixture[str]) -> None:
    sample(services)
    run_dream()
    [case] = read_cli(capsys, 'review', '--queue', 'evidence')
    case_id = str(case['id'])
    label = ['decisions', 'label', case_id, '--answer', 'contradiction']
    assert main([*label, '--general']) == 1
    assert 'require a coding case' in capsys.readouterr().err
    assert main([*label, '--reply', str(case['episode_id'])]) == 1
    assert 'require a coding case' in capsys.readouterr().err
    assert main(label) == 0
    assert services.db.execute(
        'select shareable, verified_reply_id from current_decision_labels where case_id = %s',
        (case['id'],),
    ).fetchall() == [(False, None)]


def test_review_queue_is_in_help(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as result:
        main(['decisions', 'review', '--help'])
    assert result.value.code == 0
    output = capsys.readouterr().out
    assert 'evidence' in output and 'merges' in output
