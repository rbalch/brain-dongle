"""`bdongle embed`: vectors for episodes that have none."""

import argparse
import sys
from typing import Any

from brain_dongle import config, db, embed
from brain_dongle.commands.show import _non_negative


def _positive(value: str) -> int:
    n = _non_negative(value)
    if n < 1:
        raise argparse.ArgumentTypeError('must be at least 1')
    return n


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    if cfg.embed_url is None or cfg.embed_model is None:
        print('bdongle embed: embed_url and embed_model are not configured', file=sys.stderr)
        return 1
    embedder = embed.Embedder(cfg.embed_url, cfg.embed_model)
    with db.connect(cfg.database_url) as conn:
        try:
            result = embed.run(conn, embedder, cfg.embed_model, batch=args.batch, limit=args.limit)
        except embed.EmbedError as exc:
            if exc.result is not None:
                print(f'embedded {exc.result.embedded}, cached {exc.result.cached}, left {exc.result.left}')
            print(f'bdongle embed: {exc}', file=sys.stderr)
            return 1
    print(f'embedded {result.embedded}, cached {result.cached}, left {result.left}')
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('embed', help='embed episodes that have no vector yet')
    parser.add_argument('--limit', type=_non_negative, help='most texts to send')
    parser.add_argument('--batch', type=_positive, default=32, help='texts per request (default 32)')
    parser.set_defaults(handler=run)
