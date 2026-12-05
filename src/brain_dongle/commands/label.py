"""`bdongle label`: draw the gold set, label it, list the labels."""

import argparse
import sys
from datetime import UTC, datetime
from typing import Any

import psycopg

from brain_dongle import config, db, embed, gold, llm, score
from brain_dongle.commands.episodes import print_episode
from brain_dongle.commands.show import clean

NEXT_MAX = 2000
KINDS = {'f': 'fact', 'd': 'decision', 'p': 'preference', 'b': 'behavior', 'w': 'workflow'}


def _err(message: str) -> int:
    print(f'bdongle label: {message}', file=sys.stderr)
    return 1


def _draw(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        row = conn.execute('select count(*) from gold_sample').fetchone()
        have = row[0] if row else 0
        if have and not args.redraw:
            return _err(f'gold set already drawn ({have} episodes); use --redraw')
        with conn.transaction():
            conn.execute('delete from gold_sample')
            counts = gold.draw(
                conn,
                now=datetime.now(UTC),
                seed=args.seed,
                corrected=args.corrected,
                pushback=args.pushback,
                random=args.random,
            )
    total = sum(counts.values())
    print(f'drew {total}: corrected {counts["corrected"]}, pushback {counts["pushback"]}, random {counts["random"]}')
    return 0


def _ask(prompt: str) -> str | None:
    """One line from stdin, or None at end of input."""
    try:
        return input(prompt)
    except EOFError:
        return None


def _label_one(conn: psycopg.Connection, episode_id: int) -> str:
    """Ask about one episode. Returns 'saved', 'skipped' or 'quit'."""
    while True:
        answer = _ask('durable lesson? [y/n/s/q] ')
        if answer is None or answer.strip().lower() == 'q':
            return 'quit'
        answer = answer.strip().lower()
        if answer == 's':
            return 'skipped'
        if answer == 'n':
            gold.save(conn, episode_id, False, None, None)
            return 'saved'
        if answer == 'y':
            break
    pushback: bool | None = None
    while pushback is None:
        reply = _ask('pushback? [y/n] ')
        if reply is None:
            return 'quit'
        pushback = {'y': True, 'n': False}.get(reply.strip().lower())
    lesson = ''
    while not lesson:
        reply = _ask('lesson: ')
        if reply is None:
            return 'quit'
        lesson = reply.strip()
    kind = None
    while kind is None:
        reply = _ask('kind [f/d/p/b/w]: ')
        if reply is None:
            return 'quit'
        kind = KINDS.get(reply.strip().lower())
    gold.save(conn, episode_id, True, lesson, kind, pushback=pushback)
    return 'saved'


def _present(conn: psycopg.Connection, header: str, episode_id: int) -> None:
    print(header)
    print_episode(conn, episode_id)
    nxt = conn.execute(
        'select n.ask_text from episodes e join episodes n on n.session_id = e.session_id and n.seq = e.seq + 1'
        ' where e.id = %s',
        (episode_id,),
    ).fetchone()
    print(f'next message: {clean(nxt[0], limit=NEXT_MAX) if nxt else "-"}')


def _sample_counts(conn: psycopg.Connection) -> tuple[int, int]:
    row = conn.execute(
        'select count(*), count(l.episode_id) from gold_sample s left join gold_labels l using (episode_id)'
    ).fetchone()
    assert row is not None
    return row[1], row[0]


def _label(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        done = 0
        if args.episode is not None:
            exists = conn.execute('select 1 from episodes where id = %s', (args.episode,)).fetchone()
            if exists is None:
                return _err(f'no episode {args.episode}')
            _present(conn, f'episode {args.episode}', args.episode)
            done = 1 if _label_one(conn, args.episode) == 'saved' else 0
        else:
            total = conn.execute('select count(*) from gold_sample').fetchone()
            if total is None or total[0] == 0:
                return _err('no gold set; run bdongle label draw')
            todo = conn.execute(
                'select s.episode_id, s.stratum, s.position from gold_sample s'
                ' left join gold_labels l using (episode_id) where l.episode_id is null order by s.position'
            ).fetchall()
            for episode_id, stratum, position in todo:
                if conn.execute('select 1 from episodes where id = %s', (episode_id,)).fetchone() is None:
                    continue
                _present(conn, f'[{position}/{total[0]}] episode {episode_id} ({stratum})', episode_id)
                outcome = _label_one(conn, episode_id)
                done += outcome == 'saved'
                if outcome == 'quit':
                    break
        labeled, size = _sample_counts(conn)
    print(f'labeled {done} this run, {labeled} of {size} in the sample')
    return 0


def _list(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        rows = conn.execute(
            """
            select s.episode_id, s.stratum, l.is_correction, l.kind, l.lesson, l.pushback,
                   exists (select 1 from episodes e where e.id = s.episode_id)
            from gold_sample s left join gold_labels l using (episode_id) order by s.position
            """
        ).fetchall()
        extras = conn.execute(
            """
            select l.episode_id, 'extra', l.is_correction, l.kind, l.lesson, l.pushback,
                   exists (select 1 from episodes e where e.id = l.episode_id)
            from gold_labels l where l.episode_id not in (select episode_id from gold_sample) order by l.labeled_at,
                 l.episode_id
            """
        ).fetchall()
        labeled, size = _sample_counts(conn)
    for episode_id, stratum, is_correction, kind, lesson, pushback, exists in [*rows, *extras]:
        if is_correction is None:
            verdict = '-'
        elif is_correction:
            verdict = 'yes (pushback)' if pushback else 'yes'
        else:
            verdict = 'no'
        gone = '' if exists else ' missing'
        print(f'{episode_id}{gone} {stratum} {verdict} {clean(kind) or "-"} {clean(lesson) or "-"}')
    print(f'labeled {labeled} of {size}')
    return 0


def _ratio(num: int, den: int) -> str:
    return '-' if den == 0 else f'{num / den:.2f}'


def _history(conn: psycopg.Connection) -> int:
    rows = conn.execute(
        'select at, model, prompt_version, labeled, tp, fp, fn, lessons_compared, lessons_matched, kind_right'
        ' from reflector_scores order by at desc, id desc'
    ).fetchall()
    if not rows:
        print('no scores yet')
        return 0
    for at, model, version, labeled, tp, fp, fn, compared, matched, kind_right in rows:
        print(
            f'{at.astimezone(UTC).strftime("%Y-%m-%d %H:%M")} {clean(model)} {clean(version)} n={labeled}'
            f' P={_ratio(tp, tp + fp)} R={_ratio(tp, tp + fn)} match={matched}/{compared} kind={kind_right}/{tp}'
        )
    return 0


def _print_score(result: score.Score, embedded: bool) -> None:
    tp = result.tp
    print(f'reflector {clean(result.model)} {clean(result.prompt_version)}: {result.labeled} labeled')
    print(
        f'detection: precision {_ratio(tp, tp + result.fp)} ({tp}/{tp + result.fp}),'
        f' recall {_ratio(tp, tp + result.fn)} ({tp}/{tp + result.fn})'
    )
    if result.errors:
        print(f'errors {result.errors} (bad replies)')
    if embedded:
        mean = '-' if result.mean_similarity is None else f'{result.mean_similarity:.2f}'
        print(
            f'lessons: matched {result.matched}/{result.compared} (mean similarity {mean}),'
            f' kind right {result.kind_right}/{tp}'
        )
    else:
        print(f'lessons: kind right {result.kind_right}/{tp}; match n/a (embedding not configured)')
    pt = result.pushback_tp
    print(
        f'pushback: precision {_ratio(pt, pt + result.pushback_fp)} ({pt}/{pt + result.pushback_fp}),'
        f' recall {_ratio(pt, pt + result.pushback_fn)} ({pt}/{pt + result.pushback_fn})'
    )


def _print_misses(result: score.Score) -> None:
    for pair in result.pairs:
        if pair.kind == 'error':
            print(f'error episode {pair.episode_id}: {clean(pair.reflector)}')
            continue
        print(f'{pair.kind} episode {pair.episode_id}')
        print(f'  gold: {clean(pair.gold) or "-"}')
        print(f'  reflector: {clean(pair.reflector) or "-"}')
        if pair.kind == 'mismatch' and pair.similarity is not None:
            print(f'  similarity {pair.similarity:.2f}')


def _score(args: argparse.Namespace) -> int:
    cfg = config.load()
    with db.connect(cfg.database_url) as conn:
        if args.history:
            return _history(conn)
        if cfg.llm_url is None or cfg.llm_model is None:
            return _err('llm_url and llm_model are not configured')
        total = len(score.labeled_episodes(conn))
        if total == 0:
            return _err('no labels yet')
        print(f'scoring {total} labeled episodes', file=sys.stderr)
        embedder = embed.Embedder(cfg.embed_url, cfg.embed_model) if cfg.embed_url and cfg.embed_model else None
        chat = llm.Chat(cfg.llm_url, cfg.llm_model)
        try:
            result = score.score(conn, chat, embedder, cfg.llm_model, again=args.again)
        except (llm.LLMError, embed.EmbedError) as exc:
            return _err(str(exc))
    _print_score(result, embedder is not None)
    if args.misses:
        _print_misses(result)
    return 0


def _non_negative(value: str) -> int:
    number = int(value)
    if number < 0:
        raise argparse.ArgumentTypeError('must be 0 or more')
    return number


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('label', help='label a fixed sample of episodes (the gold set)')
    parser.add_argument('--episode', type=int, help='label this one episode (in the sample or not)')
    parser.set_defaults(handler=_label)
    sub = parser.add_subparsers(dest='label_command', metavar='<subcommand>')
    draw = sub.add_parser('draw', help='draw the stratified sample')
    draw.add_argument('--seed', type=int, default=1)
    draw.add_argument('--corrected', type=_non_negative, default=20)
    draw.add_argument('--pushback', type=_non_negative, default=15)
    draw.add_argument('--random', type=_non_negative, default=15)
    draw.add_argument('--redraw', action='store_true', help='replace the sample (labels are kept)')
    draw.set_defaults(handler=_draw)
    listing = sub.add_parser('list', help='list the sample and its labels')
    listing.set_defaults(handler=_list)
    scoring = sub.add_parser('score', help='score the reflector against the labels')
    scoring.add_argument('--again', action='store_true', help='ask the model again even where a result is stored')
    scoring.add_argument('--misses', action='store_true', help='print each miss and each unmatched lesson')
    scoring.add_argument('--history', action='store_true', help='list stored runs; calls no model')
    scoring.set_defaults(handler=_score)
