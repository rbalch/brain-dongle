import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest

from brain_dongle import cli, prime
from tests.conftest import CliEnv
from tests.test_lessons import mk_lesson, seed_evidence
from tests.test_reflect import seed


def where(repo: str | None = 'web', *orgs: str) -> prime.Place:
    return prime.Place('/home/u/code/acme/web', repo, orgs)


def ids(served: list[prime.Served]) -> list[int]:
    return [s.id for s in served]


# place


def test_place_scp_remote() -> None:
    p = prime.place('/tmp/x', 'git@github.com:rbalch/brain-dongle.git')
    assert p.repo == 'brain-dongle'
    assert p.orgs[0] == 'rbalch'


def test_place_https_remote_with_nested_groups() -> None:
    p = prime.place('/home/u/code/acme/web', 'https://gitlab.example.com/group/sub/proj')
    assert p.repo == 'proj'
    assert p.orgs == ('sub', 'group', 'acme', 'code')


def test_place_ssh_remote_drops_user_host_and_port() -> None:
    p = prime.place('/', 'ssh://git@host:2222/group/repo.git/')
    assert p.repo == 'repo'
    assert p.orgs[0] == 'group'
    assert '2222' not in p.orgs
    assert 'host:2222' not in p.orgs


def test_place_plain_path_remote_keeps_every_part() -> None:
    p = prime.place('/', '/srv/git/x.git')
    assert p.repo == 'x'
    assert p.orgs[:2] == ('git', 'srv')


def test_place_file_remote_keeps_host_part() -> None:
    p = prime.place('/', 'file://host/x.git')
    assert p.repo == 'x'
    assert p.orgs[0] == 'host'


def test_place_without_a_remote_uses_the_cwd() -> None:
    p = prime.place('/home/u/code/acme/web', None)
    assert p.repo == 'web'
    assert p.orgs == ('acme', 'code')
    assert prime.place('/home/u/code/acme/web', '  ').repo == 'web'


def test_place_root_cwd_has_no_repo() -> None:
    assert prime.place('/', None).repo is None
    assert prime.place('~', None).repo is None


def test_place_case_folded_and_deduplicated() -> None:
    p = prime.place('/home/u/Code/ACME/Web', 'git@github.com:Acme/Web.git')
    assert p.repo == 'web'
    assert p.orgs == ('acme', 'code')


# pick


def test_pick_repo_scope(db: psycopg.Connection) -> None:
    mine = mk_lesson(db, 'mine', scope=('repo', 'Web'))
    mk_lesson(db, 'other', scope=('repo', 'api'))
    assert ids(prime.pick(db, where())) == [mine]


def test_pick_skips_candidate_killed_and_replaced(db: psycopg.Connection) -> None:
    live = mk_lesson(db, 'live', scope=('repo', 'web'))
    for status in ('candidate', 'killed', 'replaced'):
        mk_lesson(db, status, scope=('repo', 'web'), status=status)
    assert ids(prime.pick(db, where())) == [live]


def test_pick_org_scope(db: psycopg.Connection) -> None:
    hit = mk_lesson(db, 'org', scope=('org', 'ACME'))
    mk_lesson(db, 'elsewhere', scope=('org', 'globex'))
    assert ids(prime.pick(db, where('web', 'acme', 'code'))) == [hit]


def test_pick_global_only_for_how_ryan_works(db: psycopg.Connection) -> None:
    kept = [mk_lesson(db, k, kind=k) for k in prime.GLOBAL_KINDS]
    mk_lesson(db, 'a fact', kind='fact')
    mk_lesson(db, 'a decision', kind='decision')
    assert sorted(ids(prime.pick(db, where()))) == sorted(kept)


def test_pick_language_only_when_given(db: psycopg.Connection) -> None:
    py = mk_lesson(db, 'py', scope=('language', 'Python'), kind='preference')
    mk_lesson(db, 'rs', scope=('language', 'rust'), kind='preference')
    assert prime.pick(db, where()) == []
    assert ids(prime.pick(db, where(), language='python')) == [py]


def test_pick_language_fact_and_decision_never_cross_repos(db: psycopg.Connection) -> None:
    mk_lesson(db, 'a fact', kind='fact', scope=('language', 'python'))
    mk_lesson(db, 'a decision', kind='decision', scope=('language', 'python'))
    pref = mk_lesson(db, 'a preference', kind='preference', scope=('language', 'python'))
    assert ids(prime.pick(db, where(), language='python')) == [pref]


def test_pick_orders_by_scope_then_support_then_newer(db: psycopg.Connection) -> None:
    episodes = seed(db, ['a', 'b', 'c'])
    glob_backed = mk_lesson(db, 'g3')
    glob_old = mk_lesson(db, 'g1')
    glob_new = mk_lesson(db, 'g2')
    lang = mk_lesson(db, 'l', scope=('language', 'python'), kind='preference')
    org = mk_lesson(db, 'o', scope=('org', 'acme'))
    repo = mk_lesson(db, 'r', scope=('repo', 'web'))
    seed_evidence(db, glob_backed, [(episodes[0], 'support'), (episodes[1], 'support')])
    seed_evidence(db, glob_old, [(episodes[2], 'contradict')])
    got = prime.pick(db, where('web', 'acme'), language='python')
    assert ids(got) == [repo, org, lang, glob_backed, glob_new, glob_old]
    assert got[0].support == 0
    assert got[3].support == 2


def test_pick_limit_caps(db: psycopg.Connection) -> None:
    for i in range(5):
        mk_lesson(db, f'rule {i}')
    assert len(prime.pick(db, where(), limit=3)) == 3
    assert len(prime.pick(db, where())) == 5


def test_pick_skips_a_rule_that_breaks_the_budget(db: psycopg.Connection) -> None:
    short_old = mk_lesson(db, 'ok')
    long = mk_lesson(db, 'x' * 200, scope=('repo', 'web'))
    short_new = mk_lesson(db, 'fine', scope=('org', 'acme'))
    got = prime.pick(db, where('web', 'acme'), max_chars=60)
    assert ids(got) == [short_new, short_old]
    assert long not in ids(got)
    total = sum(len(prime.line(s)) + 1 for s in got)
    assert total <= 60


def test_pick_budget_counts_every_taken_line(db: psycopg.Connection) -> None:
    short = mk_lesson(db, 'z')
    first = mk_lesson(db, 'x' * 10)
    second = mk_lesson(db, 'y' * 10)
    third = mk_lesson(db, 'w' * 10)
    got = prime.pick(db, where(), max_chars=70)
    assert all(len(prime.line(s)) + 1 == 25 for s in got if s.id != short)
    assert ids(got) == [third, second, short]
    assert first not in ids(got)
    assert sum(len(prime.line(s)) + 1 for s in got) <= 70


# text and line


def test_text_empty_without_lessons() -> None:
    assert prime.text(where(), []) == ''


def test_text_has_header_and_lines() -> None:
    s = prime.Served(7, 'preference', 'Use uv.', 'repo', 'x', 0)
    g = prime.Served(8, 'behavior', 'Be brief.', 'global', None, 0)
    assert prime.line(s) == '- #7 [repo:x] Use uv.'
    assert prime.line(g) == '- #8 [global] Be brief.'
    out = prime.text(where(), [s, g]).splitlines()
    assert out[0] == "Ryan's lessons for web (from braindongle; cite #id when one shapes your answer):"
    assert out[1:] == ['- #7 [repo:x] Use uv.', '- #8 [global] Be brief.']


def test_text_header_falls_back_to_cwd() -> None:
    s = prime.Served(1, 'behavior', 'r', 'global', None, 0)
    header = prime.text(prime.Place('/', None, ()), [s]).splitlines()[0]
    assert header.startswith("Ryan's lessons for / (from")


# log


def test_log_writes_serve_and_positions(db: psycopg.Connection) -> None:
    a = mk_lesson(db, 'a')
    b = mk_lesson(db, 'b')
    served = [prime.Served(i, 'behavior', 'r', 'global', None, 0) for i in (b, a)]
    sid = prime.log(db, tool='claude', via='prime', where=where(), served=served, session_id='s-1', host='h')
    row = db.execute('select tool, via, source_session_id, host, cwd, repo from serves where id = %s', (sid,))
    assert row.fetchone() == ('claude', 'prime', 's-1', 'h', '/home/u/code/acme/web', 'web')
    rows = db.execute('select lesson_id, position from serve_lessons where serve_id = %s order by position', (sid,))
    assert rows.fetchall() == [(b, 1), (a, 2)]


def test_log_zero_lessons_writes_the_serve_alone(db: psycopg.Connection) -> None:
    sid = prime.log(db, tool='cli', via='prime', where=where(), served=[])
    assert isinstance(sid, int)
    assert db.execute('select count(*) from serves').fetchone() == (1,)
    assert db.execute('select count(*) from serve_lessons').fetchone() == (0,)


# CLI


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def counts(db: psycopg.Connection) -> tuple[int, int]:
    s = db.execute('select count(*) from serves').fetchone()
    n = db.execute('select count(*) from serve_lessons').fetchone()
    assert s is not None
    assert n is not None
    return s[0], n[0]


def test_prime_dry_run_writes_nothing(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    lid = mk_lesson(db, 'Use an index.', scope=('repo', 'x'))
    code, out, err = run(capsys, 'prime', '--cwd', '/home/u/code/x', '--dry-run')
    assert code == 0
    assert out.splitlines() == [
        "Ryan's lessons for x (from braindongle; cite #id when one shapes your answer):",
        f'- #{lid} [repo:x] Use an index.',
    ]
    assert 'served' not in err
    assert counts(db) == (0, 0)


def test_prime_logs_one_serve(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    mk_lesson(db, 'Use an index.', scope=('repo', 'x'))
    code, out, err = run(
        capsys, 'prime', '--cwd', '/home/u/code/x', '--tool', 'codex', '--session', 'abcdef123456', '--host', 'boxA'
    )
    assert code == 0
    assert 'Use an index.' in out
    assert err.strip() == 'served 1 lessons (serve #1)'
    assert counts(db) == (1, 1)
    row = db.execute('select tool, via, source_session_id, host, repo from serves').fetchone()
    assert row == ('codex', 'prime', 'abcdef123456', 'boxA', 'x')


def test_prime_with_nothing_to_serve(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out, err = run(capsys, 'prime', '--cwd', '/home/u/code/x')
    assert code == 0
    assert out.strip() == 'no lessons for x'
    assert err.strip() == 'served 0 lessons (serve #1)'
    assert counts(db) == (1, 0)


def test_prime_remote_overrides_the_folder(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    mk_lesson(db, 'from remote', scope=('repo', 'other'))
    mk_lesson(db, 'from folder', scope=('repo', 'folder'))
    cwd = tmp_path / 'folder'
    cwd.mkdir()
    code, out, _ = run(capsys, 'prime', '--cwd', str(cwd), '--remote', 'git@github.com:someone/other.git', '--dry-run')
    assert code == 0
    assert 'from remote' in out
    assert 'from folder' not in out


def test_prime_reads_origin_of_a_work_tree(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    mk_lesson(db, 'from origin', scope=('repo', 'upstream-name'))
    cwd = tmp_path / 'checkout'
    cwd.mkdir()
    subprocess.run(['git', '-C', str(cwd), 'init', '-q'], check=True)
    subprocess.run(
        ['git', '-C', str(cwd), 'remote', 'add', 'origin', 'git@github.com:someone/upstream-name.git'], check=True
    )
    code, out, _ = run(capsys, 'prime', '--cwd', str(cwd), '--dry-run')
    assert code == 0
    assert 'from origin' in out


def test_prime_plain_folder_uses_its_name(
    db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    mk_lesson(db, 'folder rule', scope=('repo', 'plain'))
    cwd = tmp_path / 'plain'
    cwd.mkdir()
    code, out, _ = run(capsys, 'prime', '--cwd', str(cwd), '--dry-run')
    assert code == 0
    assert 'folder rule' in out


def test_served_line_format(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    a = mk_lesson(db, 'a')
    b = mk_lesson(db, 'b')
    when = datetime(2026, 12, 7, 9, 30, tzinfo=UTC)
    first = prime.log(
        db,
        tool='claude',
        via='prime',
        where=where(),
        served=[prime.Served(i, 'behavior', 'r', 'global', None, 0) for i in (a, b)],
        session_id='0123456789abcdef',
        host='boxA',
    )
    second = prime.log(db, tool='cli', via='prime', where=prime.Place('/', None, ()), served=[])
    db.execute('update serves set at = %s where id = %s', (when, first))
    db.execute('update serves set at = %s where id = %s', (when + timedelta(hours=1), second))
    code, out, _ = run(capsys, 'served')
    assert code == 0
    stamp = when.astimezone().strftime('%Y-%m-%d %H:%M')
    stamp2 = (when + timedelta(hours=1)).astimezone().strftime('%Y-%m-%d %H:%M')
    assert out.splitlines() == [
        f'#{second} {stamp2} cli/prime - / session - → none',
        f'#{first} {stamp} claude/prime boxA web session 01234567 → #{a} #{b}',
    ]


def test_served_limit(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    for _ in range(3):
        prime.log(db, tool='cli', via='prime', where=where(), served=[])
    _, out, _ = run(capsys, 'served', '--limit', '2')
    assert [line.split()[0] for line in out.splitlines()] == ['#3', '#2']


def test_served_session_prefix(db: psycopg.Connection, cli_env: CliEnv, capsys: pytest.CaptureFixture[str]) -> None:
    hit = prime.log(db, tool='pi', via='prime', where=where(), served=[], session_id='abcd1234-rest')
    prime.log(db, tool='pi', via='prime', where=where(), served=[], session_id='%bcd1234-rest')
    _, out, _ = run(capsys, 'served', '--session', 'abcd1234')
    assert [line.split()[0] for line in out.splitlines()] == [f'#{hit}']
    _, out, _ = run(capsys, 'served', '--session', 'zzzz')
    assert out == ''
    _, out, _ = run(capsys, 'served', '--session', '%')
    assert [line.split()[0] for line in out.splitlines()] == ['#2']
    _, out, _ = run(capsys, 'served', '--session', 'a%')
    assert out == ''
    _, out, _ = run(capsys, 'served', '--session', '_bcd')
    assert out == ''


def test_prime_relative_cwd_is_made_absolute(
    db: psycopg.Connection,
    cli_env: CliEnv,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mk_lesson(db, 'from folder', scope=('repo', 'web'))
    folder = tmp_path / 'web'
    folder.mkdir()
    monkeypatch.chdir(folder)
    code, out, _ = run(capsys, 'prime', '--cwd', '.')
    assert code == 0
    assert 'for web (' in out
    assert 'from folder' in out
    row = db.execute('select cwd, repo from serves').fetchone()
    assert row == (str(folder.resolve()), 'web')
