"""Frozen model comparisons and read-only Spark checks through the CLI."""

import json
import subprocess
from collections.abc import Generator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle.cli import main
from tests.conftest import CliEnv
from tests.fakesystemone import FakeSystemOne
from tests.test_cr_datasets import CAP, REPLY, build, edit, seed, signature

STOCK = ('stock', 'stock-policy', 'stock-policy-memory')
PERSONAL = ('code-ryan', 'code-ryan-policy-memory')
FINGERPRINT = 'a' * 64
TIB = 1024**4
GIB = 1024**3


def coding_case(
    db: psycopg.Connection,
    name: str,
    day: int,
    *,
    action: bool = False,
    late_review: bool = False,
    **kwargs: Any,
) -> int:
    case = seed(db, name, day, source='inferred', **kwargs)
    revision = db.execute('select evidence from decision_case_revisions where case_id = %s', (case.id,)).fetchone()
    assert revision is not None
    evidence = revision[0]
    if action:
        evidence['category'] = 'ask-versus-act'
        offer = evidence['state']['turns'][-1]['text']
        for option, text in zip(evidence['options'], ('Ask', 'Allow'), strict=True):
            offer = offer.replace(option['text'], text)
            option['text'] = text
        evidence['state']['turns'][-1]['text'] = offer
        db.execute('update turns set text = %s where id = %s', (offer, case.turns[1]))
        db.execute(
            'insert into decision_case_revisions (case_id, evidence, evidence_through, fingerprint) '
            "select case_id, %s, evidence_through + interval '1 second', %s "
            'from decision_case_revisions where case_id = %s',
            (Jsonb(evidence), signature(evidence), case.id),
        )
    reviewed = datetime(2025, 6, 18 if late_review else day, 15, tzinfo=UTC)
    db.execute(
        'insert into decision_labels (case_id, case_revision_id, source, answer, shareable, verified_reply_id, created_at) '
        "select l.case_id, r.id, 'review', l.answer, true, l.verified_reply_id, %s "
        'from decision_labels l join decision_case_revisions r on r.case_id = l.case_id '
        'where l.case_id = %s order by r.evidence_through desc limit 1',
        (reviewed, case.id),
    )
    return case.id


@pytest.fixture
def cohort(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> dict:
    memory = coding_case(db, 'prior-memory-marker', 1)
    coding_case(db, 'unrelated-client-marker', 2, client='synthetic-client')
    coding_case(db, 'future-review-marker', 3, late_review=True)
    validation = coding_case(db, 'validation-marker', 4)
    group = str(uuid4())
    incorrect = coding_case(db, 'action-test-marker', 8, action=True, session=group)
    correct = coding_case(db, 'reply-test-marker', 8, reply=True, session=group, seq=2)
    coding_case(db, 'future-case-marker', 22)
    manifest = build(capsys)
    assert manifest['counts'] == {'train': 2, 'validation': 1, 'test': 2}, manifest['exclusions']
    return {
        'manifest': manifest,
        'cases': [incorrect, correct],
        'validation': validation,
        'memory': memory,
    }


@contextmanager
def fake_model(model: str, *, missing_reply: bool = False) -> Generator[FakeSystemOne]:
    fake = FakeSystemOne()

    def predict(body: dict) -> dict:
        question = body['questions']['choice']
        assert question['type'] == 'choice'
        if 'action-test-marker' in question['instructions']:
            answer = {'choice': '2', 'probabilities': {'1': 0.2, '2': 0.8}}
        else:
            answer = {'choice': '1', 'probabilities': {'1': 0.9, '2': 0.1}}
        answers = {'choice': {'type': 'choice', **answer}}
        if missing_reply and 'reply-test-marker' in question['instructions']:
            answers = {}
        return {'model': model, 'answers': answers}

    fake.reply = predict
    fake.start()
    try:
        yield fake
    finally:
        fake.stop()


def configure_models(env: CliEnv, stock: FakeSystemOne, personal: FakeSystemOne | None = None) -> None:
    settings = f'decision_url = "{stock.url}"\ndecision_model = "synthetic-stock-v1"\n'
    if personal:
        settings += f'code_ryan_url = "{personal.url}"\ncode_ryan_model = "synthetic-code-ryan-v2"\n'
    env.config.write_text(settings)


def score_args(cohort: dict) -> list[str]:
    return ['models', 'score', 'code-ryan', '--set', str(cohort['manifest']['id']), '--json']


def score(cohort: dict, capsys: CAP) -> dict:
    assert main(score_args(cohort)) == 0
    return json.loads(capsys.readouterr().out)


def assert_stock(report: dict, cohort: dict) -> None:
    assert report['case_ids'] == cohort['cases']
    assert report['manifest_hash'] == cohort['manifest']['manifest_hash']
    assert report['split'] == 'test'
    assert report['observed'] is None
    for name in STOCK:
        variant = report['variants'][name]
        assert variant['case_ids'] == cohort['cases']
        assert variant['model_revision'] == 'synthetic-stock-v1'
        assert bool(variant['input_policy']) == (name != 'stock')
        data = variant['simulated']
        assert (data['total'], data['labeled'], data['scored'], data['correct']) == (2, 2, 2, 1)
        assert data['accuracy'] == 0.5 and data['coverage'] == 1
        assert (data['false_approvals'], data['prompts_saved'], data['approval_labeled']) == (1, 1, 1)
        assert data['abstentions'] == data['errors'] == 0
        assert data['mean_latency_ms'] >= 0
        assert data['calibration'][-1] == {
            'lower': 0.8,
            'upper': 1.0,
            'count': 2,
            'mean_confidence': pytest.approx(0.85),
            'accuracy': 0.5,
        }
        assert data['by_task']['ask-versus-act']['accuracy'] == 0
        assert data['by_task']['planning']['accuracy'] == 1
        assert data['by_task']['review']['labeled'] == 0
        assert data['by_task']['review']['accuracy'] is None


def test_scores_stock(cohort: dict, cli_env: CliEnv, capsys: CAP) -> None:
    with fake_model('synthetic-stock-v1') as stock:
        configure_models(cli_env, stock)
        report = score(cohort, capsys)
    assert_stock(report, cohort)
    for name in PERSONAL:
        assert report['variants'][name]['status'] == 'unavailable'
        assert report['variants'][name]['simulated'] is None


def test_scores_personalized(cohort: dict, cli_env: CliEnv, capsys: CAP) -> None:
    with fake_model('synthetic-stock-v1') as stock, fake_model('synthetic-code-ryan-v2') as personal:
        configure_models(cli_env, stock, personal)
        report = score(cohort, capsys)
    assert_stock(report, cohort)
    for name in PERSONAL:
        variant = report['variants'][name]
        assert variant['status'] == 'scored'
        assert variant['case_ids'] == cohort['cases']
        assert variant['model_revision'] == 'synthetic-code-ryan-v2'
    posts = [body for method, path, body in personal.requests if (method, path) == ('POST', '/v1/systemone')]
    assert len(posts) == 4
    assert ['prior-memory-marker' in json.dumps(body) for body in posts] == [False, False, True, True]


def test_missing_reply(cohort: dict, cli_env: CliEnv, capsys: CAP) -> None:
    with fake_model('synthetic-stock-v1', missing_reply=True) as stock:
        configure_models(cli_env, stock)
        report = score(cohort, capsys)
    data = report['variants']['stock']['simulated']
    assert (data['total'], data['labeled'], data['scored'], data['correct']) == (2, 2, 1, 0)
    assert (data['errors'], data['abstentions'], data['coverage']) == (1, 1, 0.5)
    assert data['calibration'][-1]['count'] == 1


def test_scoring_is_read_only_and_scopes_memory(
    cohort: dict, db: psycopg.Connection, cli_env: CliEnv, capsys: CAP
) -> None:
    def snapshot() -> list[list[tuple]]:
        return [
            db.execute(query).fetchall()
            for query in (
                'select * from decision_policies order by id',
                'select * from decision_policy_activations order by id',
                'select * from decision_cohorts order by id',
                'select * from decision_runs order by id',
                'select * from training_sets order by id',
                'select * from training_examples order by set_id, case_id',
            )
        ]

    before = snapshot()
    with fake_model('synthetic-stock-v1') as stock:
        configure_models(cli_env, stock)
        config_before = cli_env.config.read_bytes()
        result = score(cohort, capsys)
    assert snapshot() == before
    assert cli_env.config.read_bytes() == config_before
    requests = [body for method, _, body in stock.requests if method == 'POST']
    assert len(requests) == 6
    for i, request in enumerate(requests):
        body = json.dumps(request)
        assert all(
            marker not in body
            for marker in (
                'future-case-marker',
                'future-review-marker',
                'unrelated-client-marker',
                'validation-marker',
                REPLY,
            )
        )
        assert ('prior-memory-marker' in body) == (i >= 4)
        assert ('action-test-marker' in body) == (i % 2 == 0)
        assert ('reply-test-marker' in body) == (i % 2 == 1)
        assert 'label' not in request['state']['case']
    assert result['variants']['stock-policy-memory']['retrieval_ids'] == {
        str(case_id): [cohort['memory']] for case_id in cohort['cases']
    }


@pytest.mark.parametrize('change', ['label', 'manifest', 'validation'])
def test_rejects_invalid_manifest(
    cohort: dict, db: psycopg.Connection, cli_env: CliEnv, capsys: CAP, change: str
) -> None:
    if change == 'label':
        edit(cohort['cases'][0], capsys, '2')
        reason = 'stale-label'
    elif change == 'manifest':
        db.execute("update training_sets set manifest_hash = repeat('f', 64)")
        reason = 'manifest-hash'
    else:
        db.execute(
            "insert into decision_cohorts (name, kind, cases) values ('validation', 'coding', %s)",
            (Jsonb([{'case_id': cohort['cases'][0]}]),),
        )
        reason = 'prompt-tuning'
    with fake_model('synthetic-stock-v1') as stock:
        configure_models(cli_env, stock)
        assert main(score_args(cohort)) != 0
        assert reason in capsys.readouterr().err
        assert stock.requests == []


@pytest.fixture
def spark(monkeypatch: pytest.MonkeyPatch, cli_env: CliEnv) -> tuple[dict, Mock]:
    snapshot = {
        'measured_at': datetime.now(UTC).isoformat(),
        'shared_memory_bytes': 80 * GIB,
        'free_disk_bytes': TIB,
        'healthy': True,
        'active_requests': 0,
        'nvfp4_model': True,
        'base_fingerprint': FINGERPRINT,
        'bf16_base': True,
        'training_tool': True,
        'converter': True,
        'recovery': True,
    }
    cli_env.config.write_text(
        '[train_doctor]\n'
        'ssh_host = "synthetic-spark"\n'
        'work_dir = "/scratch/synthetic"\n'
        'bf16_dir = "/checkpoints/synthetic"\n'
        f'bf16_fingerprint = "{FINGERPRINT}"\n'
        'decision_port = 8123\n'
        'nvfp4_model = "synthetic-nvfp4-v1"\n'
        'training_tool = "synthetic-trainer"\n'
        'converter = "synthetic-converter"\n'
        'recovery_unit = "synthetic-inkling.service"\n'
        'min_shared_memory_bytes = 50_000_000_000\n'
        'min_free_disk_bytes = 100_000_000_000\n'
    )

    def probe(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess:
        assert args[0] == 'ssh' and args[-2] == 'synthetic-spark'
        assert kwargs.get('shell', False) is False
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(snapshot).encode(), stderr=b'')

    transport = Mock(side_effect=probe)
    monkeypatch.setattr(subprocess, 'run', transport)
    return snapshot, transport


def doctor(capsys: CAP, status: int) -> dict:
    assert main(['train', 'doctor', '--host', 'dgx', '--json']) == status
    return json.loads(capsys.readouterr().out)


def assert_read_only(transport: Mock) -> None:
    transport.assert_called_once()
    command = transport.call_args.args[0][-1]
    assert command.startswith('python3 -B -c ')
    assert not any(word in command for word in ('systemctl stop', 'systemctl restart', 'systemd-run ', 'pip install'))


def test_complete_doctor(spark: tuple[dict, Mock], capsys: CAP) -> None:
    _, transport = spark
    result = doctor(capsys, 0)
    assert result['bf16_training'] == result['nvfp4_serving'] == 'ready'
    assert result['nvfp4_service'] == 'healthy'
    assert result['checks']['base_fingerprint']['value'] == FINGERPRINT
    assert result['checks']['shared_memory_bytes']['value'] == 80 * GIB
    assert_read_only(transport)


def test_serving_without_training_base(spark: tuple[dict, Mock], capsys: CAP) -> None:
    snapshot, transport = spark
    snapshot.update(bf16_base=False, base_fingerprint=None, converter=False)
    result = doctor(capsys, 1)
    assert result['nvfp4_service'] == 'healthy'
    assert result['bf16_training'] == result['nvfp4_serving'] == 'not ready'
    assert result['checks']['bf16_base']['status'] == 'missing'
    assert result['checks']['converter']['status'] == 'missing'
    assert_read_only(transport)


@pytest.mark.parametrize(
    ('key', 'value', 'reason', 'status'),
    [
        ('measured_at', '2000-01-01T00:00:00+00:00', 'freshness', 'stale'),
        ('active_requests', 3, 'active_requests', 'busy'),
        ('healthy', False, 'healthy', 'failed'),
        ('free_disk_bytes', 1, 'free_disk_bytes', 'low'),
        ('base_fingerprint', None, 'base_fingerprint', 'unknown'),
        ('base_fingerprint', 'b' * 64, 'base_fingerprint', 'mismatch'),
        ('training_tool', False, 'training_tool', 'missing'),
        ('recovery', None, 'recovery', 'unknown'),
        ('shared_memory_bytes', 1, 'shared_memory_bytes', 'low'),
    ],
)
def test_separate_doctor_failures(
    spark: tuple[dict, Mock], capsys: CAP, key: str, value: object, reason: str, status: str
) -> None:
    snapshot, transport = spark
    snapshot[key] = value
    result = doctor(capsys, 1)
    assert result['checks'][reason]['status'] == status
    assert 'not ready' in (result['bf16_training'], result['nvfp4_serving'])
    assert_read_only(transport)


def test_unreachable_doctor(spark: tuple[dict, Mock], capsys: CAP) -> None:
    _, transport = spark
    transport.side_effect = subprocess.TimeoutExpired('ssh', 15)
    result = doctor(capsys, 1)
    assert result['checks']['host']['status'] == 'unreachable'
    assert result['bf16_training'] == result['nvfp4_serving'] == 'not ready'
    assert_read_only(transport)


def test_doctor_default_needs_no_transport(spark: tuple[dict, Mock], cli_env: CliEnv, capsys: CAP) -> None:
    _, transport = spark
    cli_env.config.unlink()
    result = doctor(capsys, 1)
    assert result['checks']['host']['status'] == 'unconfigured'
    transport.assert_not_called()


def test_walkthrough(cohort: dict, spark: tuple[dict, Mock], cli_env: CliEnv, capsys: CAP) -> None:
    snapshot, transport = spark
    doctor_config = cli_env.config.read_text()
    with fake_model('synthetic-stock-v1') as stock:
        configure_models(cli_env, stock)
        assert main(score_args(cohort)[:-1]) == 0
        scores = capsys.readouterr().out
    cli_env.config.write_text(doctor_config)
    snapshot.update(bf16_base=False, base_fingerprint=None, converter=False)
    assert main(['train', 'doctor', '--host', 'dgx']) == 1
    readiness = capsys.readouterr().out
    assert all(name in scores for name in (*STOCK, *PERSONAL))
    assert scores.count('1/2 correct') == 3 and scores.count('unavailable') == 2
    assert 'BF16 base: missing' in readiness and 'NVFP4 service: healthy' in readiness
    assert_read_only(transport)
    with capsys.disabled():
        print(scores, end='')
        print(readiness, end='')
        print('Service changes: 0')
