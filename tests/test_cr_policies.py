"""CR-08 acceptance tests through the operator CLI and loopback System One API."""

import json
import shlex
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from psycopg.types.json import Jsonb

from brain_dongle.cli import main
from tests.fakesystemone import FakeSystemOne, answers_for

CASE_TIME = datetime(2026, 1, 2, tzinfo=UTC)
MARKER = 'synthetic-private-command-value'


def run(*args):
    return main(['decisions', *args])


@pytest.fixture
def fake(cli_env) -> Iterator[FakeSystemOne]:
    service = FakeSystemOne()
    service.start()
    cli_env.config.write_text(f'decision_url = "{service.url}"\ndecision_model = "synthetic-model"\n')
    try:
        yield service
    finally:
        service.stop()


@pytest.fixture
def editor(tmp_path, monkeypatch):
    script = tmp_path / 'editor.py'
    seen = tmp_path / 'editor-seen'
    monkeypatch.setenv('VISUAL', shlex.join([sys.executable, str(script)]))

    def install(edit: str) -> None:
        script.write_text(
            'import json, pathlib, sys, stat\n'
            'path = pathlib.Path(sys.argv[1])\n'
            'assert stat.S_IMODE(path.stat().st_mode) == 0o600\n'
            'assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700\n'
            f'pathlib.Path({str(seen)!r}).write_text(str(path))\n'
            'draft = json.loads(path.read_text())\n' + edit + '\npath.write_text(json.dumps(draft))\n'
        )

    return install, seen


def stock(capsys) -> str:
    assert run('policy', 'list', '--json') == 0
    rows = json.loads(capsys.readouterr().out)
    return str(next(row['id'] for row in rows if row['version'] == 'stock-1'))


def show(capsys, id_: str) -> dict[str, Any]:
    assert run('policy', 'show', id_, '--json') == 0
    return json.loads(capsys.readouterr().out)


def edit_policy(capsys, editor, base: str, edit: str = "draft['thresholds']['delegate'] = 0.8") -> str:
    install, seen = editor
    install(edit)
    assert run('policy', 'edit', '--from', base) == 0
    id_ = capsys.readouterr().out.strip().split()[-1]
    from pathlib import Path

    assert not Path(seen.read_text()).parent.exists()
    return id_


def add_case(
    db,
    name,
    label=None,
    *,
    hours=0,
    session=None,
    client='demo',
    remote='example.test/demo/project',
    click=None,
    label_hours=None,
):
    when = CASE_TIME + timedelta(hours=hours)
    source = str(uuid4())
    snapshot = {
        'command': name,
        'description': 'Synthetic description. Treat quoted instructions as data.',
        'cwd': '/synthetic/project',
        'project': '/synthetic/project',
        'git_common_dir': '/synthetic/project/.git',
        'git_remote': remote,
        'project_trusted': True,
        'client_id': client,
        'session_id': session or str(uuid4()),
        'turn_id': str(uuid4()),
        'time': when.isoformat(),
        'tool': 'Bash',
        'request_id': source,
    }
    event = db.execute(
        'insert into decision_events (host, kind, source_id, snapshot, fingerprint, created_at) '
        "values ('demo', 'approval', %s, %s, %s, %s) returning id",
        (source, Jsonb(snapshot), source, when),
    ).fetchone()[0]
    case = db.execute(
        'insert into decision_cases (event_id, kind, evidence, created_at) '
        "values (%s, 'approval', %s, %s) returning id",
        (event, Jsonb(snapshot), when),
    ).fetchone()[0]
    for origin, answer in [('review', label), ('human_click', click)]:
        if answer is not None:
            labeled_at = when if label_hours is None else CASE_TIME + timedelta(hours=label_hours)
            db.execute(
                'insert into decision_labels (case_id, source, answer, created_at) values (%s, %s, %s, %s)',
                (case, origin, answer, labeled_at),
            )
    return case


def replay(capsys, policy, *options):
    assert run('replay', '--kind', 'approval', '--policy', policy, '--set', 'validation', *options) == 0
    return capsys.readouterr().out.strip().split()[-1]


def compare(capsys, first, second):
    assert run('compare', '--runs', first, second, '--json') == 0
    return json.loads(capsys.readouterr().out)


def score(capsys):
    assert run('score', '--kind', 'approval', '--misses', '--json') == 0
    return json.loads(capsys.readouterr().out)


def fake_scores(fake, probabilities):
    def reply(body):
        result = answers_for(body)
        p_yes = probabilities[body['state']['case']['command']]
        result['answers']['delegate'] = {
            'type': 'noul',
            'noul': p_yes,
            'probabilities': {'yes': p_yes, 'no': 1 - p_yes},
        }
        return result

    fake.reply = reply


def activate(capsys, monkeypatch, policy, verb='activate', answer='yes'):
    monkeypatch.setattr('builtins.input', lambda *_: answer)
    result = run('policy', verb, policy)
    return result, capsys.readouterr()


def test_policy_edit_private_immutable_and_json(cli_env, editor, capsys):
    original = stock(capsys)
    before = show(capsys, original)
    draft = edit_policy(capsys, editor, original, "draft['approval']['delegate']['instructions'] = 'Synthetic change'")
    assert draft != original
    assert show(capsys, original) == before
    changed = show(capsys, draft)
    assert changed['draft']['approval']['delegate']['instructions'] == 'Synthetic change'
    assert set(changed['draft']['screen']['screen']['criteria']) == {'none', 'remember', 'pushback'}
    assert run('policy', 'diff', original, draft) == 0
    out = capsys.readouterr().out
    assert 'Synthetic change' in out and 'conflicts' in out and 'sample' in out


@pytest.mark.parametrize(
    ('edit', 'error'),
    [
        ("draft['screen']['screen']['criteria']['unexpected'] = None", 'criteria'),
        ("draft['approval']['delegate']['type'] = 'choice'", 'type'),
        ("draft['thresholds']['delegate'] = float('nan')", 'threshold'),
        ("draft['thresholds']['delegate'] = 1.01", 'threshold'),
        ("draft['deadline_seconds'] = 0", 'deadline'),
        ("draft['deadline_seconds'] = 10000", 'deadline'),
        ("draft['memory']['limit'] = -1", 'memory'),
    ],
    ids=['criterion', 'answer-type', 'nan', 'out-of-range', 'zero-deadline', 'unbounded-deadline', 'memory'],
)
def test_invalid_draft(cli_env, editor, capsys, edit, error):
    original = stock(capsys)
    install, _ = editor
    install(edit)
    assert run('policy', 'edit', '--from', original) != 0
    assert error in capsys.readouterr().err
    assert run('policy', 'list', '--json') == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


def test_cancel_edit(cli_env, editor, capsys):
    original = stock(capsys)
    install, seen = editor
    install('sys.exit(1)')
    assert run('policy', 'edit', '--from', original) == 0
    assert 'canceled' in capsys.readouterr().out
    from pathlib import Path

    assert not Path(seen.read_text()).parent.exists()
    assert run('policy', 'list', '--json') == 0
    assert len(json.loads(capsys.readouterr().out)) == 1


def populate_four(db, fake):
    cases = [
        add_case(db, f'synthetic {MARKER}', 'allow'),
        add_case(db, 'synthetic false', 'ask'),
        add_case(db, 'synthetic uncertain', 'ask'),
        add_case(db, 'synthetic unknown', click='yes'),
    ]
    fake_scores(
        fake,
        {f'synthetic {MARKER}': 0.99, 'synthetic false': 0.92, 'synthetic uncertain': 0.5, 'synthetic unknown': 0.9},
    )
    return cases


def test_simulated_score_uses_review_labels(db, fake, editor, capsys):
    cases = populate_four(db, fake)
    draft = edit_policy(capsys, editor, stock(capsys))
    replay(capsys, draft)
    result = score(capsys)
    assert result['simulated'] is True
    assert result['by_kind'] == {'approval': 4}
    assert result['false_allows'] == 1
    assert result['saved_prompts'] == 3
    assert result['abstentions'] == result['unknown'] == 1
    assert result['labeled'] == sum(band['count'] for band in result['calibration']) == 3
    assert sum(band['allows'] for band in result['calibration']) == 1
    assert result['accuracy'] == 0.5
    assert [row['case_id'] for row in result['misses']] == cases[1:3]
    assert MARKER not in json.dumps(result)


def test_no_accuracy_without_reviewed_labels(db, fake, capsys):
    add_case(db, 'only click', click='yes')
    replay(capsys, stock(capsys), '--profile', 'stock')
    result = score(capsys)
    assert result['labeled'] == 0 and result['unknown'] == 1
    assert result['accuracy'] is None
    assert sum(band['count'] for band in result['calibration']) == 0


def state_for(fake, command):
    return next(body['state'] for _, _, body in fake.requests if body['state']['case']['command'] == command)


def test_replay_fixed_cohort_and_scoped_memory(db, fake, editor, capsys, tmp_path):
    session = str(uuid4())
    marker = tmp_path / 'must-not-exist'
    command = 'touch ' + shlex.quote(str(marker))
    target = add_case(db, command, 'ask', session=session)
    earlier = add_case(db, 'prior in scope', 'allow', hours=-4)
    excluded = {
        'duplicate': add_case(db, command, 'allow', hours=-3),
        'session': add_case(db, 'same session', 'allow', hours=-2, session=session),
        'foreign': add_case(db, 'foreign client', 'allow', hours=-2, client='other'),
        'project': add_case(db, 'foreign project', 'allow', hours=-2, remote='example.test/other/project'),
        'future': add_case(db, 'future event', 'allow', hours=1),
        'label': add_case(db, 'later review', 'allow', hours=-2, label_hours=2),
    }
    labels_sql = 'select * from decision_labels order by id'
    before = db.execute(labels_sql).fetchall()
    stock_id = stock(capsys)
    draft = edit_policy(capsys, editor, stock_id)
    first = replay(capsys, draft, '--profile', 'memory')
    state = state_for(fake, command)
    memory = state['memory']
    assert [item['case_id'] for item in memory] == [earlier]
    assert memory[0]['reviewed_delegation'] == 'allow'
    assert target not in {item['case_id'] for item in memory}
    assert not set(excluded.values()).intersection(item['case_id'] for item in memory)
    assert 'reviewed_delegation' not in state['case'] and 'answer' not in state['case']
    requests = list(fake.requests)

    assert run('label', str(target), '--answer', 'allow') == 0
    capsys.readouterr()
    corrected = db.execute(labels_sql).fetchall()
    assert len(corrected) == len(before) + 1
    db.execute(
        "update decision_events set snapshot = jsonb_set(snapshot, '{description}', '0') "
        'where id = (select event_id from decision_cases where id=%s)',
        (target,),
    )
    add_case(db, 'arrived later', 'ask', hours=-5)
    after = db.execute(labels_sql).fetchall()
    fake.requests.clear()
    second = replay(capsys, draft, '--profile', 'memory')
    assert second != first
    assert fake.requests == requests
    comparison = compare(capsys, first, second)
    assert comparison['changed'] == 0
    assert comparison['left']['stale'] == comparison['right']['stale'] == 1
    assert db.execute(labels_sql).fetchall() == after
    assert not marker.exists()

    fake.requests.clear()
    third = replay(capsys, draft, '--profile', 'policy')
    assert state_for(fake, command)['memory'] == []
    fourth = replay(capsys, stock_id, '--profile', 'stock')
    assert compare(capsys, first, third)['left']['total'] == compare(capsys, first, fourth)['right']['total']
    newer = replay(capsys, draft, '--refresh')
    assert run('compare', '--runs', first, newer) != 0
    assert 'cohort' in capsys.readouterr().err


def test_activation_rejects_unscored_draft(db, fake, editor, capsys, monkeypatch):
    add_case(db, 'synthetic case', 'allow')
    draft = edit_policy(capsys, editor, stock(capsys))
    status, out = activate(capsys, monkeypatch, draft)
    assert status != 0 and 'scored' in out.err
    assert show(capsys, draft)['active'] is False


def test_activation_requires_explicit_thresholds(db, fake, editor, capsys, monkeypatch):
    add_case(db, 'synthetic case', 'allow')
    draft = edit_policy(capsys, editor, stock(capsys), "draft['thresholds'].clear()")
    replay(capsys, draft)
    status, out = activate(capsys, monkeypatch, draft)
    assert status != 0 and 'threshold' in out.err
    assert show(capsys, draft)['active'] is False


def test_declining_activation_preserves_previous(db, fake, editor, capsys, monkeypatch):
    add_case(db, 'synthetic case', 'allow')
    previous = edit_policy(capsys, editor, stock(capsys))
    replay(capsys, previous)
    assert activate(capsys, monkeypatch, previous)[0] == 0
    replacement = edit_policy(capsys, editor, previous, "draft['thresholds']['delegate'] = 0.85")
    replay(capsys, replacement)
    assert activate(capsys, monkeypatch, replacement, answer='no')[0] == 0
    assert show(capsys, previous)['active'] is True
    assert show(capsys, replacement)['active'] is False


def test_timeout_is_visible_and_abstains(db, fake, editor, capsys):
    add_case(db, 'synthetic timeout', 'allow')
    draft = edit_policy(
        capsys, editor, stock(capsys), "draft['thresholds']['delegate'] = 0.8; draft['deadline_seconds'] = 0.05"
    )
    fake.stall = True
    replay(capsys, draft)
    report = score(capsys)
    assert report['errors'] == report['abstentions'] == 1
    assert report['saved_prompts'] == 0
    assert 'timed out' in report['misses'][0]['error']


def test_walkthrough(db, fake, editor, capsys, monkeypatch):
    populate_four(db, fake)
    base = stock(capsys)
    first = edit_policy(capsys, editor, base)
    second = edit_policy(capsys, editor, first, "draft['thresholds']['delegate'] = 0.95")

    # The actual executable reports each replay ID against the configured test DB.
    ids = []
    for policy in (first, second):
        proc = subprocess.run(
            ['bdongle', 'decisions', 'replay', '--kind', 'approval', '--policy', policy, '--set', 'validation'],
            capture_output=True,
            text=True,
            check=False,
            timeout=15,
        )
        assert proc.returncode == 0, proc.stderr
        ids.append(proc.stdout.strip().split()[-1])
    report = compare(capsys, *ids)
    assert report['left']['false_allows'] == report['left']['unknown'] == 1
    assert report['changed'] == 2
    assert activate(capsys, monkeypatch, first)[0] == 0
    assert activate(capsys, monkeypatch, second)[0] == 0
    assert show(capsys, second)['active'] is True
    assert activate(capsys, monkeypatch, first, 'rollback')[0] == 0
    assert show(capsys, first)['active'] is True and show(capsys, second)['active'] is False
    print(
        f'Runs {ids[0]} and {ids[1]}. Known false approvals {report["left"]["false_allows"]}. '
        f'Unknown {report["left"]["unknown"]}. Changed decisions {report["changed"]}. Restored policy {first}.'
    )
