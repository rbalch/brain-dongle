"""`bdongle dream`: reflect every ready episode, yielding to other users of the Spark, until a set time."""

import argparse
import re
import sys
import time
from datetime import UTC, datetime, timedelta
from typing import Any

from brain_dongle import config, db, decision_advice, decision_screen, dream, embed, llm
from brain_dongle.commands.embed import _positive
from brain_dongle.commands.show import _non_negative

DEFAULT_CONCURRENCY = 8
_HHMM = re.compile(r'(\d{1,2}):(\d{2})')


def now() -> datetime:
    return datetime.now(UTC)


def sleep(seconds: float) -> None:
    time.sleep(seconds)


def _hhmm(value: str) -> tuple[int, int]:
    match = _HHMM.fullmatch(value)
    if match is None or int(match[1]) > 23 or int(match[2]) > 59:
        raise argparse.ArgumentTypeError('must be a time like 06:30')
    return int(match[1]), int(match[2])


def next_occurrence(start: datetime, hour: int, minute: int) -> datetime:
    """The next local wall-clock time `hour:minute` strictly after `start` (today, or tomorrow when it has passed)."""
    local = start.astimezone()
    day = local.date()
    target = datetime(day.year, day.month, day.day, hour, minute).astimezone()
    if target <= local:
        later = day + timedelta(days=1)
        target = datetime(later.year, later.month, later.day, hour, minute).astimezone()
    return target


def _counts(r: dream.Result) -> str:
    failed = f', failed {r.episodes_failed}' if r.episodes_failed else ''
    return (
        f'reflected {r.reflected} (pushback {r.pushback}, corrections {r.corrections}), lessons new {r.new}, '
        f'reinforced {r.reinforced}, narrowed {r.narrowed}, replaced {r.replaced}, left {r.left}{failed}'
    )


def _report(r: dream.Result) -> None:
    print(_counts(r))
    if r.screen_skipped:
        print(f'System One screen: confident skips {r.screen_skipped}')
    if r.remembered_filed or r.remembered_failed:
        print(f'remembered: {r.remembered_filed} filed, {r.remembered_failed} failed')
    if r.promoted or r.held:
        print(f'judged: {r.promoted} promoted, {r.held} held')


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.llm_url is None or cfg.llm_model is None or cfg.embed_url is None or cfg.embed_model is None:
        print('bdongle dream: llm_url/llm_model and embed_url/embed_model must be configured', file=sys.stderr)
        return 1
    llm_url, model = cfg.llm_url, cfg.llm_model
    start = now()
    until = next_occurrence(start, *args.until) if args.until else None
    with db.connect(cfg.database_url) as conn:
        try:
            result = dream.run(
                conn,
                llm.Chat(llm_url, model),
                embed.Embedder(cfg.embed_url, cfg.embed_model),
                cfg.embed_model,
                model,
                now=start,
                until=until,
                limit=args.limit,
                concurrency=args.concurrency,
                busy=lambda: llm.running(llm_url),
                sleep=lambda seconds: sleep(seconds),
                clock=lambda: now(),
                judge=cfg.judge,
                screen=decision_screen.live(conn, cfg),
                advice=decision_advice.live(conn, cfg),
                nightly=cfg if cfg.decision_nightly else None,
            )
        except dream.AlreadyRunning as exc:
            print(f'bdongle dream: {exc}', file=sys.stderr)
            return 1
        except dream.DreamFailed as exc:
            _report(exc.result)
            print(f'bdongle dream: {exc}', file=sys.stderr)
            return 1
    _report(result)
    if result.hit_until and until is not None:
        print(f'stopped at --until {until:%H:%M}')
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('dream', help='reflect every ready episode, yielding to other users of the Spark')
    parser.add_argument('--until', type=_hhmm, help='stop starting new episodes at this local time (HH:MM)')
    parser.add_argument(
        '--limit', type=_non_negative, help='most episodes to reflect and items per nightly decision stage'
    )
    parser.add_argument(
        '--concurrency', type=_positive, default=DEFAULT_CONCURRENCY, help='requests at a time (default 8)'
    )
    parser.set_defaults(handler=run)
