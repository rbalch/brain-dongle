"""The `bdongle` command. Subcommands are the modules of `brain_dongle.commands`."""

import argparse
import importlib
import pkgutil
import sys
from collections.abc import Sequence

from brain_dongle import __version__, commands


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog='bdongle', description='brain-dongle collector and store')
    parser.add_argument('--version', action='version', version=f'bdongle {__version__}')
    subparsers = parser.add_subparsers(dest='command', metavar='<command>')
    for info in sorted(pkgutil.iter_modules(commands.__path__), key=lambda m: m.name):
        importlib.import_module(f'{commands.__name__}.{info.name}').register(subparsers)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, 'handler', None)
    if handler is None:
        parser.print_help()
        return 2
    return handler(args) or 0


if __name__ == '__main__':
    sys.exit(main())
