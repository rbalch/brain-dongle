"""`bdongle prime`: print the lessons a session starting in a folder should get, and log the serve."""

import argparse
import subprocess
import sys
from pathlib import Path
from typing import Any

from brain_dongle import config, db, prime
from brain_dongle.commands.show import clean


def _origin(cwd: str) -> str | None:
    try:
        done = subprocess.run(
            ['git', '-C', cwd, 'remote', 'get-url', 'origin'], capture_output=True, text=True, timeout=10, check=False
        )
    except (OSError, subprocess.SubprocessError):
        return None
    url = done.stdout.strip()
    return url if done.returncode == 0 and url else None


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    cwd = str(Path(args.cwd).expanduser().absolute())
    remote = args.remote if args.remote is not None else _origin(cwd)
    where = prime.place(cwd, remote)
    with db.connect(cfg.database_url) as conn:
        served = prime.pick(conn, where)
        serve_id = (
            None
            if args.dry_run
            else prime.log(
                conn, tool=args.tool, via='prime', where=where, served=served, session_id=args.session, host=args.host
            )
        )
    out = prime.text(where, served)
    print(out if out else f'no lessons for {clean(prime.label(where))}')
    if serve_id is not None:
        print(f'served {len(served)} lessons (serve #{serve_id})', file=sys.stderr)
    return 0


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser('prime', help='print the lessons for a session starting in a folder')
    parser.add_argument('--cwd', required=True, help='the folder the session starts in')
    parser.add_argument('--remote', help='the git remote URL (default: origin of the folder, when it is a work tree)')
    parser.add_argument('--tool', choices=('claude', 'codex', 'pi', 'cli'), default='cli')
    parser.add_argument('--session', help='the tool session id, kept in the served log')
    parser.add_argument('--host', help='the host name, kept in the served log')
    parser.add_argument('--dry-run', action='store_true', help='print the lessons without logging the serve')
    parser.set_defaults(handler=run)
