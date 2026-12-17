"""Exercise frozen dataset creation, verification and export through the CLI."""

import hashlib
import importlib
import json
import stat
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg.types.json import Jsonb

from brain_dongle.cli import main
from tests.conftest import CliEnv
from tests.episode_fixtures import mk_session, mk_turn
from tests.test_migrate import one

CAP = pytest.CaptureFixture[str]
THROUGH = '2025-06-20'
OPTIONS = [{'id': '1', 'text': 'Use a named constant'}, {'id': '2', 'text': 'Keep the literal'}]
REPLY = 'Choose Use a named constant.'
SECRET = 'Authorization: Bearer ' + 'synthetic-example-token-By82hmQ'
CWD = '/tmp/synthetic-workspace'
SPLITS = ('train', 'validation', 'test')


def signature(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


@dataclass
class Case:
    id: int
    source_ids: list[str]
    turns: list[int]


def seed(
    db: psycopg.Connection,
    name: str = 'retries',
    day: int = 1,
    *,
    session: str | None = None,
    seq: int = 0,
    reply: bool = False,
    text: str | None = None,
    client: str | None = None,
    source: str = 'review',
    missing: bool = False,
    future: bool = False,
    at: datetime | None = None,
) -> Case:
    native_session = session or str(uuid4())
    when = at or datetime(2025, 6, day, 14, tzinfo=UTC)
    sessions = db.execute('select id from sessions where source_session_id = %s', (native_session,)).fetchone()
    sid = (
        sessions[0]
        if sessions
        else mk_session(db, native_session, cwd=CWD, started=when, meta={'client_id': client} if client else None)
    )
    question = f'How should we configure {name}?'
    offer = f'{question} {OPTIONS[0]["text"]} or {OPTIONS[1]["text"]}.'
    messages = [('user', text or f'Help configure {name}.'), ('assistant', offer)]
    source_ids = []
    ids = []
    references = []
    outcome = {'kind': 'unknown', 'evidence_id': None, 'option': None, 'target_eligible': False}
    for i, (role, content) in enumerate([*messages, *([('user', REPLY)] if reply else [])]):
        tid = mk_turn(db, sid, seq + i, role, content)
        stamp = when + timedelta(seconds=1 if i == 2 or (future and i == 0) else 0)
        native_id = str(uuid4())
        db.execute('update turns set ts = %s, source_turn_id = %s where id = %s', (stamp, native_id, tid))
        ids.append(tid)
        if i < 2:
            source_ids.append(native_id)
            references.append(
                {'id': str(uuid4()) if missing and i == 0 else native_id, 'at': stamp.isoformat(), 'role': role}
            )
        else:
            outcome = {
                'kind': 'explicit',
                'evidence_id': native_id,
                'at': stamp.isoformat(),
                'fingerprint': signature(content),
                'option': '1',
                'target_eligible': True,
            }
    state = {'turns': [{'role': role, 'text': content} for role, content in messages], 'question': question}
    evidence = {
        'scope': {
            'host': 'hostA',
            'tool': 'claude',
            'session': native_session,
            'project': CWD,
            'cwd': CWD,
            'client': client,
        },
        'source_ids': references,
        'prompt_version': 'coding-extract-1',
        'model': 'synthetic-inkling',
        'category': 'planning',
        'state': state,
        'options': OPTIONS,
        'case_time': when.isoformat(),
        'outcome': outcome,
    }
    event = one(
        db,
        'insert into decision_events (host, kind, source_id, snapshot, fingerprint) '
        "values ('hostA', 'coding', %s, %s, %s) returning id",
        (str(uuid4()), Jsonb(state), signature(state)),
    )[0]
    case = one(
        db,
        "insert into decision_cases (event_id, kind, evidence) values (%s, 'coding', %s) returning id",
        (event, Jsonb(evidence)),
    )[0]
    revision = one(
        db,
        'insert into decision_case_revisions (case_id, evidence, evidence_through, fingerprint) '
        'values (%s, %s, %s, %s) returning id',
        (case, Jsonb(evidence), when + timedelta(days=1), signature(evidence)),
    )[0]
    db.execute(
        'insert into decision_labels (case_id, case_revision_id, source, answer, shareable, verified_reply_id) '
        "values (%s, %s, %s, '1', %s, %s)",
        (case, revision, source, source == 'review', outcome['evidence_id']),
    )
    return Case(case, source_ids, ids)


def json_command(cap: CAP, *args: str) -> dict:
    assert main(['train', *args, '--json']) == 0
    return json.loads(cap.readouterr().out)


def build(cap: CAP, *args: str, through: str = THROUGH) -> dict:
    return json_command(cap, 'build', '--domain', 'code', '--through', through, *args)


def edit(case_id: int, cap: CAP, answer: str = '1', *, general: bool = True) -> None:
    args = ['decisions', 'label', str(case_id), '--answer', answer]
    assert main([*args, *(['--general'] if general else [])]) == 0
    cap.readouterr()


def show(set_id: int, cap: CAP) -> dict:
    return json_command(cap, 'show', str(set_id), '--examples', '100')


def export(set_id: int, cap: CAP, path: Path, format_: str = 'decision') -> dict:
    assert main(['train', 'export', str(set_id), '--format', format_, '--out', str(path)]) == 0
    cap.readouterr()
    return json.loads((path / 'manifest.json').read_text())


def check_failure(set_id: int, cap: CAP, path: Path, reason: str) -> str:
    assert main(['train', 'verify', str(set_id)]) != 0
    assert reason in cap.readouterr().err
    assert main(['train', 'export', str(set_id), '--format', 'decision', '--out', str(path)]) != 0
    error = cap.readouterr().err
    assert reason in error
    assert not path.exists()
    return error


def test_chronological_groups_and_exclusions(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    early = seed(db, 'early', 1)
    duplicate = seed(db, 'early', 2)
    shared, other = str(uuid4()), str(uuid4())
    crossing = seed(db, 'linked', 3, session=shared)
    across = seed(db, 'changed topic', 7, session=shared, seq=2)
    bridge = seed(db, 'linked', 3, session=other)
    last_link = seed(db, 'later topic', 10, session=other, seq=2)
    a, b, c, d, e, tuned = (seed(db, f'topic {day}', day) for day in (4, 5, 6, 8, 9, 11))
    db.execute(
        "insert into decision_cohorts (name, kind, cases) values ('validation', 'coding', %s)",
        (Jsonb([{'case_id': tuned.id}]),),
    )
    set_id = build(capsys)['id']
    result = show(set_id, capsys)
    examples = result['examples']
    assert early.source_ids != duplicate.source_ids
    assert (
        next(x for x in examples if x['case_id'] == early.id)['group']
        == next(x for x in examples if x['case_id'] == duplicate.id)['group']
    )
    expected = {'train': {early.id, duplicate.id, a.id, b.id}, 'validation': {c.id, d.id}, 'test': {e.id}}
    by_split = {split: [x for x in examples if x['split'] == split] for split in SPLITS}
    assert {split: {x['case_id'] for x in rows} for split, rows in by_split.items()} == expected
    for left, right in pairwise(SPLITS):
        assert {x['group'] for x in by_split[left]}.isdisjoint(x['group'] for x in by_split[right])
        assert max(x['case_time'] for x in by_split[left]) < min(x['case_time'] for x in by_split[right])
    assert {x['case_id']: x['reason'] for x in result['exclusions']} == {
        **dict.fromkeys((crossing.id, across.id, bridge.id, last_link.id), 'spanning-splits'),
        tuned.id: 'prompt-tuning',
    }
    assert all(result['boundaries'][split]['end'] for split in SPLITS)


def test_empty_set_and_dry_run(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    preview = build(capsys, '--dry-run')
    assert preview['counts'] == dict.fromkeys(SPLITS, 0)
    assert set(preview['boundaries']) == set(SPLITS)
    assert one(db, 'select count(*) from training_sets') == (0,)
    assert one(db, 'select count(*) from training_examples') == (0,)
    saved = build(capsys)
    assert preview['manifest_hash'] == saved['manifest_hash']
    assert build(capsys) == saved
    assert json_command(capsys, 'sets')['sets'][0]['id'] == saved['id']
    assert json_command(capsys, 'status')['sets'] == 1


def test_local_cutoff(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP, monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as env:
        env.setenv('TZ', 'America/New_York')
        time.tzset()
        try:
            midnight = datetime(2025, 6, 21, 4, tzinfo=UTC)
            early = seed(db, 'before', at=midnight - timedelta(seconds=1))
            outside = seed(db, 'after', at=midnight)
            result = show(build(capsys)['id'], capsys)
            assert [item['case_id'] for item in result['examples']] == [early.id]
            assert outside.id not in {item['case_id'] for item in result['exclusions']}
        finally:
            env.undo()
            time.tzset()


def exclusion(case: Case, cap: CAP, reason: str) -> None:
    result = show(build(cap)['id'], cap)
    assert result['examples'] == []
    assert result['exclusions'] == [{'case_id': case.id, 'reason': reason}]


def test_excludes_bearer(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    exclusion(seed(db, text=SECRET), capsys, 'secret')


def test_excludes_client_fact(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    exclusion(
        seed(db, client='synthetic-client', text='Synthetic-client batches invoices nightly.'), capsys, 'private-scope'
    )


def test_excludes_missing_source_id(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    exclusion(seed(db, missing=True), capsys, 'missing-evidence')


def test_excludes_future_turn(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    exclusion(seed(db, future=True), capsys, 'future-input')


def test_excludes_inferred_label(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    exclusion(seed(db, source='inferred'), capsys, 'unreviewed')


def test_excludes_withdrawn_review(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> None:
    case = seed(db)
    edit(case.id, capsys, general=False)
    exclusion(case, capsys, 'sharing-withdrawn')


@pytest.fixture
def verified(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP) -> tuple[Case, dict]:
    case = seed(db)
    saved = build(capsys)
    assert saved['counts']['train'] == 1
    assert main(['train', 'verify', str(saved['id'])]) == 0
    capsys.readouterr()
    return case, saved


def test_rejects_relabel_and_preserves_manifest(verified: tuple[Case, dict], capsys: CAP, tmp_path: Path) -> None:
    case, saved = verified
    set_id = saved['id']
    published = tmp_path / 'published'
    export(set_id, capsys, published)
    old = (published / 'manifest.json').read_bytes()
    original = show(set_id, capsys)
    edit(case.id, capsys, '2')
    check_failure(set_id, capsys, tmp_path / 'stale', 'stale-label')
    assert (published / 'manifest.json').read_bytes() == old
    assert show(set_id, capsys)['manifest_hash'] == original['manifest_hash']
    assert json_command(capsys, 'status')['invalidated'] == 1


def test_rejects_deleted_evidence(
    db: psycopg.Connection, verified: tuple[Case, dict], capsys: CAP, tmp_path: Path
) -> None:
    case, saved = verified
    db.execute('delete from turns where id = %s', (case.turns[0],))
    check_failure(saved['id'], capsys, tmp_path / 'removed', 'missing-evidence')


def test_rejects_group_in_two_splits(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP, tmp_path: Path) -> None:
    first = seed(db, 'duplicate', 1)
    second = seed(db, 'duplicate', 2)
    saved = build(capsys)
    assert main(['train', 'verify', str(saved['id'])]) == 0
    capsys.readouterr()
    assert first.id != second.id
    db.execute(
        "update training_examples set split = 'test' where set_id = %s and case_id = %s", (saved['id'], second.id)
    )
    check_failure(saved['id'], capsys, tmp_path / 'mixed', 'mixed-group')


def test_rejects_hash_tampering(
    db: psycopg.Connection, verified: tuple[Case, dict], capsys: CAP, tmp_path: Path
) -> None:
    _, saved = verified
    db.execute("update training_examples set content_hash = repeat('a', 64) where set_id = %s", (saved['id'],))
    check_failure(saved['id'], capsys, tmp_path / 'tampered', 'content-hash')


def test_rejects_secret_inserted_in_evidence(
    db: psycopg.Connection, verified: tuple[Case, dict], capsys: CAP, tmp_path: Path
) -> None:
    case, saved = verified
    db.execute('update turns set text = %s where id = %s', (SECRET, case.turns[0]))
    out = check_failure(saved['id'], capsys, tmp_path / 'secret', 'secret')
    assert SECRET not in out


def test_rejects_revoked_sharing(verified: tuple[Case, dict], capsys: CAP, tmp_path: Path) -> None:
    case, saved = verified
    edit(case.id, capsys, general=False)
    check_failure(saved['id'], capsys, tmp_path / 'review', 'sharing-withdrawn')


def unsafe_export(verified: tuple[Case, dict], cap: CAP, out: Path, reason: str) -> None:
    assert main(['train', 'export', str(verified[1]['id']), '--format', 'decision', '--out', str(out)]) != 0
    assert reason in cap.readouterr().err


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    path = tmp_path / 'checkout'
    path.mkdir()
    git = path / '.git'
    git.mkdir()
    (git / 'HEAD').write_text('ref: refs/heads/synthetic\n')
    (git / 'refs').mkdir()
    (git / 'objects').mkdir()
    return path


def test_rejects_checkout(verified: tuple[Case, dict], capsys: CAP, repo: Path) -> None:
    out = repo / 'training'
    unsafe_export(verified, capsys, out, 'Git checkout')
    assert not out.exists()


def test_rejects_symlink(verified: tuple[Case, dict], capsys: CAP, tmp_path: Path, repo: Path) -> None:
    alias = tmp_path / 'alias'
    alias.symlink_to(repo)
    unsafe_export(verified, capsys, alias / 'training', 'symlink')
    assert not (repo / 'training').exists()


def test_rejects_network_mount(
    verified: tuple[Case, dict], capsys: CAP, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module('brain_dongle.training_export')
    monkeypatch.setattr(module, '_mount_type', lambda _path: 'nfs4')
    out = tmp_path / 'network'
    unsafe_export(verified, capsys, out, 'local filesystem')
    assert not out.exists()


def test_rejects_existing_output(verified: tuple[Case, dict], capsys: CAP, tmp_path: Path) -> None:
    out = tmp_path / 'old'
    out.mkdir()
    existing = out / 'keep'
    existing.write_text('synthetic old export')
    unsafe_export(verified, capsys, out, 'already exists')
    assert list(out.iterdir()) == [existing]
    assert existing.read_text() == 'synthetic old export'


def test_write_failure_leaves_no_output(
    verified: tuple[Case, dict], capsys: CAP, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    module = importlib.import_module('brain_dongle.training_export')
    write_file = module._write_file

    def fail_second(directory: int, name: str, content: bytes) -> None:
        if name == 'validation.jsonl':
            raise OSError('synthetic write failure')
        write_file(directory, name, content)

    monkeypatch.setattr(module, '_write_file', fail_second)
    before = set(tmp_path.iterdir())
    unsafe_export(verified, capsys, tmp_path / 'partial', 'cannot write export')
    assert set(tmp_path.iterdir()) == before


def test_walkthrough(db: psycopg.Connection, cli_env: CliEnv, capsys: CAP, tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as help_exit:
        main(['train', 'build', '--help'])
    assert help_exit.value.code == 0
    assert '--through' in capsys.readouterr().out

    plain = seed(db, 'without reply', 1)
    with_reply = seed(db, 'with reply', 3, reply=True)
    last = seed(db, 'new outcome', 5)
    saved = build(capsys)
    rebuilt = build(capsys)
    assert saved == rebuilt
    set_id = saved['id']
    counts = saved['counts']
    assert counts == dict.fromkeys(SPLITS, 1)
    assert main(['train', 'verify', str(set_id)]) == 0
    capsys.readouterr()

    paths = {name: tmp_path / name for name in ('decision', 'chat', 'again')}
    decision = export(set_id, capsys, paths['decision'])
    chat = export(set_id, capsys, paths['chat'], 'chat')
    assert export(set_id, capsys, paths['again']) == decision
    by_case = (plain, with_reply, last)
    total = {'decision': 0, 'chat': 0}
    for name, manifest in (('decision', decision), ('chat', chat)):
        directory = paths[name]
        assert stat.S_IMODE(directory.stat().st_mode) == 0o700
        assert manifest['manifest_hash'] == saved['manifest_hash']
        assert stat.S_IMODE((directory / 'manifest.json').stat().st_mode) == 0o600
        for split, case in zip(SPLITS, by_case, strict=True):
            path = directory / f'{split}.jsonl'
            assert stat.S_IMODE(path.stat().st_mode) == 0o600
            data = path.read_bytes()
            assert manifest['files'][split]['sha256'] == hashlib.sha256(data).hexdigest()
            records = [json.loads(line) for line in data.splitlines()]
            entries = manifest['files'][split]['examples']
            assert len(entries) == len(records)
            total[name] += len(records)
            if name == 'chat' and case != with_reply:
                assert records == []
                continue
            [record] = records
            [entry] = entries
            assert entry['source_ids'] == case.source_ids
            assert (entry['case_id'], entry['label'], entry['split']) == (case.id, '1', split)
            assert CWD not in str(record) and 'hostA' not in str(record)
            if name == 'decision':
                assert set(record) == {'state', 'question', 'type', 'options', 'label', 'group'}
                assert record['type'] == 'choice'
                assert record['label'] == '1'
                assert record['group'] == entry['group']
                assert record['options'] == {x['id']: x['text'] for x in OPTIONS}
                assert REPLY not in str(record['state'])
            else:
                assert record['messages'][-1] == {'role': 'assistant', 'content': REPLY}
                assert REPLY not in str(record['messages'][:-1])
    assert total == {'decision': 3, 'chat': 1}
    assert (paths['decision'] / 'manifest.json').read_bytes() == (paths['again'] / 'manifest.json').read_bytes()
    edit(last.id, capsys, '2')
    error = check_failure(set_id, capsys, tmp_path / 'stale', 'stale-label')
    with capsys.disabled():
        print(f'Splits {counts}')
        print(f'Manifest hashes {saved["manifest_hash"]} {rebuilt["manifest_hash"]}')
        print(f'Export rows {total}')
        print(f'Stale export rejected: {error.strip()}')
