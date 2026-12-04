"""DR-01: the gold set. Synthetic episodes only."""

import io
import re
from datetime import timedelta

import psycopg
import pytest

from brain_dongle import cli, episodes, gold
from brain_dongle.commands import episodes as episodes_cmd
from tests.conftest import CliEnv
from tests.episode_fixtures import at, mk_call, mk_session, mk_turn, turn_id

NOW = at(120)  # two hours after the seeded turns: tail episodes are not yet eligible


def mk_candidate(db: psycopg.Connection, sid: str, *, corrected: bool = False, next_ask: str = 'continue') -> None:
    """A session of two episodes: the candidate, then a tail (no next episode, ended 1-2 h before NOW)."""
    s = mk_session(db, sid)
    mk_turn(db, s, 0, 'user', f'ask {sid}')
    mk_turn(db, s, 1, 'assistant', 'reply')
    mk_turn(db, s, 2, 'user', next_ask)
    mk_turn(db, s, 3, 'assistant', 'tail reply')
    if corrected:
        mk_call(db, turn_id(db, s, 1), outcome='denied')


def world(db: psycopg.Connection, *, corrected: int = 0, pushback: int = 0, other: int = 0) -> None:
    for i in range(corrected):
        mk_candidate(db, f'c{i}', corrected=True)
    for i in range(pushback):
        mk_candidate(db, f'p{i}', next_ask='no, try again')
    for i in range(other):
        mk_candidate(db, f'o{i}', next_ask='continue please')
    episodes.build(db)


def sample(db: psycopg.Connection) -> list[tuple[int, str, int]]:
    return db.execute('select episode_id, stratum, position from gold_sample order by position').fetchall()


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    capsys.readouterr()
    code = cli.main(['label', *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def run_with(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, stdin: str, *argv: str
) -> tuple[int, str, str]:
    monkeypatch.setattr('sys.stdin', io.StringIO(stdin))
    return run(capsys, *argv)


def labels(db: psycopg.Connection) -> list[tuple]:
    return db.execute('select episode_id, is_correction, lesson, kind from gold_labels order by episode_id').fetchall()


def pushbacks(db: psycopg.Connection) -> list[tuple]:
    return db.execute('select episode_id, pushback from gold_labels order by episode_id').fetchall()


def test_draw_strata_positions_and_seed(db: psycopg.Connection) -> None:
    world(db, corrected=3, pushback=2, other=4)
    counts = gold.draw(db, now=NOW, corrected=2, pushback=1, random=2)
    assert counts == {'corrected': 2, 'pushback': 1, 'random': 2}
    rows = sample(db)
    assert [r[2] for r in rows] == [1, 2, 3, 4, 5]
    assert [r[1] for r in rows] == ['corrected'] * 2 + ['pushback'] + ['random'] * 2
    ids = [r[0] for r in rows]
    assert len(set(ids)) == 5
    db.execute('delete from gold_sample')
    gold.draw(db, now=NOW, corrected=2, pushback=1, random=2)
    assert [r[0] for r in sample(db)] == ids
    db.execute('delete from gold_sample')
    gold.draw(db, now=NOW, seed=2, corrected=2, pushback=1, random=2)
    assert [r[0] for r in sample(db)] != ids


def test_short_strata_give_what_they_have(db: psycopg.Connection) -> None:
    world(db, corrected=1, pushback=0, other=1)
    assert gold.draw(db, now=NOW) == {'corrected': 1, 'pushback': 0, 'random': 1}


def test_pushback_matches_the_next_ask_not_its_own(db: psycopg.Connection) -> None:
    s = mk_session(db, 'pb')
    for i, (role, text) in enumerate(
        [('user', 'plain ask'), ('assistant', 'r'), ('user', 'Actually do y'), ('assistant', 'r'), ('user', 'tail')]
    ):
        mk_turn(db, s, i, role, text)
    s2 = mk_session(db, 'own')
    for i, (role, text) in enumerate(
        [('user', 'no, own ask'), ('assistant', 'r'), ('user', 'fine'), ('assistant', 'r')]
    ):
        mk_turn(db, s2, i, role, text)
    episodes.build(db)
    plain = db.execute("select id from episodes where ask_text = 'plain ask'").fetchone()
    assert plain is not None
    assert gold.draw(db, now=NOW, corrected=0, pushback=5, random=0) == {'corrected': 0, 'pushback': 1, 'random': 0}
    assert [r[0] for r in sample(db)] == [plain[0]]
    assert gold.PUSHBACK.match('No, stop')


def test_eligibility_by_age(db: psycopg.Connection) -> None:
    s = mk_session(db, 'solo')
    mk_turn(db, s, 0, 'user', 'only ask')
    mk_turn(db, s, 1, 'assistant', 'r')
    episodes.build(db)
    ended = db.execute('select ended_at from episodes').fetchone()
    assert ended is not None
    assert gold.draw(db, now=ended[0] + timedelta(hours=1), random=5)['random'] == 0
    assert gold.draw(db, now=ended[0] + timedelta(hours=25), random=5)['random'] == 1


def test_draw_cli_twice_and_redraw(cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    world(db, corrected=1, other=2)
    code, out, _ = run(capsys, 'draw')
    assert code == 0
    assert re.match(r'drew \d+: corrected \d+, pushback \d+, random \d+\n', out)
    n = len(sample(db))
    first = sample(db)[0][0]
    db.execute('insert into gold_labels (episode_id, is_correction) values (%s, false)', (first,))
    code, out, err = run(capsys, 'draw')
    assert code == 1
    assert err.strip() == f'bdongle label: gold set already drawn ({n} episodes); use --redraw'
    code, out, _ = run(capsys, 'draw', '--redraw')
    assert code == 0
    assert labels(db) == [(first, False, None, None)]


def three_row_sample(db: psycopg.Connection) -> list[int]:
    world(db, other=4)
    gold.draw(db, now=NOW, corrected=0, pushback=0, random=3)
    return [r[0] for r in sample(db)]


def test_label_walk(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three_row_sample(db)
    code, out, _ = run_with(capsys, monkeypatch, 'y\ny\n\nnever mock the database\nx\nb\nn\nq\n')
    assert code == 0
    assert labels(db) == sorted([(ids[0], True, 'never mock the database', 'behavior'), (ids[1], False, None, None)])
    assert 'durable lesson? [y/n/s/q]' in out
    assert 'pushback? [y/n]' in out
    assert pushbacks(db) == sorted([(ids[0], True), (ids[1], False)])
    assert '[1/3]' in out
    assert 'next message:' in out
    assert 'labeled 2 this run, 2 of 3 in the sample' in out
    assert f'[3/3] episode {ids[2]}' in out


def test_label_skip_then_eof(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    three_row_sample(db)
    code, out, _ = run_with(capsys, monkeypatch, 's\n')
    assert code == 0
    assert labels(db) == []
    assert 'labeled 0 this run, 0 of 3 in the sample' in out


def test_label_no_sample(cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    code, _, err = run_with(capsys, monkeypatch, '')
    assert code == 1
    assert err.strip() == 'bdongle label: no gold set; run bdongle label draw'


def test_label_episode_extra_and_list(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three_row_sample(db)
    extra = db.execute('select id from episodes where id <> all(%s) order by id', (ids,)).fetchone()
    assert extra is not None
    code, out, _ = run_with(capsys, monkeypatch, 'n\n', '--episode', str(extra[0]))
    assert code == 0
    assert labels(db) == [(extra[0], False, None, None)]
    code, out, _ = run(capsys, 'list')
    assert code == 0
    lines = out.splitlines()
    assert f'{extra[0]} extra no - -' in lines
    assert lines[-1] == 'labeled 0 of 3'
    assert len(lines) == 3 + 1 + 1
    assert lines[0].startswith(f'{ids[0]} random - - -')


def test_label_missing_episode(
    cli_env: CliEnv, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    code, _, err = run_with(capsys, monkeypatch, '', '--episode', '99999')
    assert code == 1
    assert err.strip() == 'bdongle label: no episode 99999'


def test_list_marks_deleted_episode(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = three_row_sample(db)
    db.execute('delete from episodes where id = %s', (ids[0],))
    code, out, _ = run(capsys, 'list')
    assert code == 0
    assert out.splitlines()[0] == f'{ids[0]} missing random - - -'


def test_check_constraint_rejects_correction_without_lesson(db: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute('insert into gold_labels (episode_id, is_correction) values (1, true)')


def test_save_upserts(db: psycopg.Connection) -> None:
    gold.save(db, 7, False, None, None)
    gold.save(db, 7, True, 'use an index', 'preference')
    assert labels(db) == [(7, True, 'use an index', 'preference')]


def test_print_episode(db: psycopg.Connection, capsys: pytest.CaptureFixture[str]) -> None:
    world(db, other=1)
    eid = db.execute('select min(id) from episodes').fetchone()
    assert eid is not None
    capsys.readouterr()
    assert episodes_cmd.print_episode(db, eid[0]) is True
    assert 'ask o0' in capsys.readouterr().out
    assert episodes_cmd.print_episode(db, 99999) is False


def test_label_walk_skips_deleted_episode(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three_row_sample(db)
    db.execute('delete from episodes where id = %s', (ids[0],))
    code, out, _ = run_with(capsys, monkeypatch, 'n\nq\n')
    assert code == 0
    assert '[1/3]' not in out
    assert f'[2/3] episode {ids[1]}' in out
    assert labels(db) == [(ids[1], False, None, None)]


def test_label_pushback_no_stores_a_durable_lesson_without_pushback(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    ids = three_row_sample(db)
    code, _, _ = run_with(capsys, monkeypatch, 'y\nn\nUse uv.\np\ny\ny\nRun the tests.\nb\nq\n')
    assert code == 0
    assert labels(db) == sorted([(ids[0], True, 'Use uv.', 'preference'), (ids[1], True, 'Run the tests.', 'behavior')])
    assert pushbacks(db) == sorted([(ids[0], False), (ids[1], True)])
    code, out, _ = run(capsys, 'list')
    lines = out.splitlines()
    assert lines[0].startswith(f'{ids[0]} random yes preference Use uv.')
    assert lines[1].startswith(f'{ids[1]} random yes (pushback) behavior Run the tests.')


def test_list_shows_no_for_a_negative_label(
    cli_env: CliEnv, db: psycopg.Connection, capsys: pytest.CaptureFixture[str]
) -> None:
    ids = three_row_sample(db)
    gold.save(db, ids[0], False, None, None)
    assert run(capsys, 'list')[1].splitlines()[0].startswith(f'{ids[0]} random no - -')


def test_save_refuses_pushback_without_a_durable_lesson(db: psycopg.Connection) -> None:
    with pytest.raises(ValueError):
        gold.save(db, 7, False, None, None, pushback=True)
    assert labels(db) == []
    gold.save(db, 7, True, 'use an index', 'preference', pushback=True)
    assert pushbacks(db) == [(7, True)]
    gold.save(db, 7, True, 'use an index', 'preference')
    assert pushbacks(db) == [(7, False)]


def test_check_constraint_rejects_pushback_without_a_durable_lesson(db: psycopg.Connection) -> None:
    with pytest.raises(psycopg.errors.CheckViolation):
        db.execute('insert into gold_labels (episode_id, is_correction, pushback) values (1, false, true)')
