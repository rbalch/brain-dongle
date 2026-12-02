"""`bdongle ship`: push tool files and a heartbeat to the inbox."""

import argparse
import sys
from pathlib import Path
from typing import Any

from brain_dongle import ship


def source_arg(text: str) -> tuple[str, Path]:
    name, sep, path = text.partition('=')
    if not sep or not path:
        raise argparse.ArgumentTypeError(f'expected NAME=PATH, got {text!r}')
    if name not in ship.SOURCE_NAMES:
        raise argparse.ArgumentTypeError(f'unknown source {name!r} (choose from {", ".join(ship.SOURCE_NAMES)})')
    return name, Path(path).expanduser()


def host_arg(text: str) -> str:
    if not text or text[0] in '-.' or '/' in text:
        raise argparse.ArgumentTypeError(f'invalid host name {text!r}')
    return text


def run(args: argparse.Namespace) -> int:
    sources = ship.default_sources() | dict(args.source or [])
    shipper = ship.Shipper(
        dest=args.dest,
        host=args.host or ship.default_host(),
        sources=sources,
        state_dir=Path(args.state_dir) if args.state_dir else ship.default_state_dir(),
        dry_run=args.dry_run,
    )
    heartbeat, code = shipper.ship()
    if not args.dry_run:
        for name, result in heartbeat['sources'].items():
            detail = result.get('error') or (f'{result["files"]} files' if 'files' in result else '')
            line = f'{name}: {result["status"]} {detail}'.rstrip()
            print(line, file=sys.stderr if result['status'] == 'error' else sys.stdout)
    return code


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('ship', help='rsync tool files and an atuin snapshot to the inbox')
    parser.add_argument('--dest', required=True, help='rsync target, e.g. ryan@brain-dongle:/var/lib/braindongle/inbox')
    parser.add_argument('--host', type=host_arg, help='host name for the inbox directory (default: short hostname)')
    parser.add_argument(
        '--source',
        action='append',
        type=source_arg,
        metavar='NAME=PATH',
        help='override a source path; NAME is claude, codex, pi or atuin',
    )
    parser.add_argument('--state-dir', help='where the snapshot and heartbeat are staged')
    parser.add_argument('--dry-run', action='store_true', help='print the rsync commands and heartbeat, change nothing')
    parser.set_defaults(handler=run)
