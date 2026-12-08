"""`bdongle judge`: check lesson evidence with the model, and score the judge on the gold labels."""

import argparse
import sys
from typing import Any

from brain_dongle import config, db, judge, llm, score
from brain_dongle.commands.show import clean


def _err(message: str) -> int:
    print(f'bdongle judge: {message}', file=sys.stderr)
    return 1


def _lesson(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.llm_url is None or cfg.llm_model is None:
        return _err('llm_url and llm_model are not configured')
    with db.connect(cfg.database_url) as conn:
        if conn.execute('select 1 from lessons where id = %s', (args.id,)).fetchone() is None:
            return _err(f'no lesson {args.id}')
        chat = llm.Chat(cfg.llm_url, cfg.llm_model)
        try:
            done = judge.judge_lesson(conn, chat, args.id, model=cfg.llm_model, again=args.again)
        except llm.LLMError as exc:
            return _err(str(exc))
    if not done:
        print('nothing to judge')
        return 0
    for episode_id, verdict in done:
        mark = '✓' if verdict.shows else '✗'
        tail = ' (says everywhere)' if verdict.everywhere else ''
        print(f'{mark} episode {episode_id}: {clean(verdict.why)}{tail}')
    return 0


def _percent(num: int, den: int) -> str:
    return '-' if den == 0 else f'{round(100 * num / den)}%'


def _answer(value: bool) -> str:
    return 'yes' if value else 'no'


def _score(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.llm_url is None or cfg.llm_model is None:
        return _err('llm_url and llm_model are not configured')
    with db.connect(cfg.database_url) as conn:
        labels = score.labeled_episodes(conn)
        if not labels:
            return _err('no labels yet')
        if not any(label[2] for label in labels):
            return _err('no labels with a lesson')
        chat = llm.Chat(cfg.llm_url, cfg.llm_model)
        try:
            result = judge.score(conn, chat, seed=args.seed)
        except llm.LLMError as exc:
            return _err(str(exc))
    print(f'judged {result.pairs} pairs')
    print(f'yes: {result.yes_right}/{result.yes_total} ({_percent(result.yes_right, result.yes_total)})')
    print(f'no: {result.no_right}/{result.no_total} ({_percent(result.no_right, result.no_total)})')
    if args.misses:
        for episode_id, rule, expected, verdict in result.misses:
            print(
                f'episode {episode_id} expected {_answer(expected)} got {_answer(verdict.shows)}: '
                f'{clean(rule)} — {clean(verdict.why)}'
            )
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('judge', help='check lesson evidence with the model')
    sub = parser.add_subparsers(dest='judge_command', metavar='<subcommand>', required=True)
    lesson = sub.add_parser('lesson', help='judge the support evidence of one lesson')
    lesson.add_argument('id', type=int)
    lesson.add_argument('--again', action='store_true', help='judge rows that already have a verdict')
    lesson.set_defaults(handler=_lesson)
    scoring = sub.add_parser('score', help='score the judge on the gold labels; writes nothing')
    scoring.add_argument('--misses', action='store_true', help='print each miss')
    scoring.add_argument('--seed', type=int, default=1)
    scoring.set_defaults(handler=_score)
