"""`bdongle pull`: fill the inbox from a host's tool session trees and atuin history, locally or over ssh."""

import argparse
import logging
import shlex
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from brain_dongle import config, db, pull

log = logging.getLogger(__name__)

SKIP_WINDOW = '12 hours'


def recent_ok(conn: Any, host: str) -> str | None:
    row = conn.execute(
        "select to_char(started_at at time zone 'UTC', 'YYYY-MM-DD HH24:MI') from pull_attempts "
        f"where host = %s and status = 'ok' and started_at > now() - interval '{SKIP_WINDOW}' "
        'order by id desc limit 1',
        (host,),
    ).fetchone()
    return row[0] if row else None


def summary(result: pull.PullResult) -> str:
    parts = []
    for name, source in result.sources.items():
        parts.append(f'{name} {source["files"]}' if source['status'] == 'ok' else f'{name} {source["status"]}')
    return ', '.join(parts)


def run(args: argparse.Namespace) -> int:
    cfg = config.load()
    inbox: Path = args.inbox or cfg.inbox
    if args.staging is not None:
        staging, root = args.staging.resolve(), inbox.resolve()
        if staging == root or root in staging.parents:
            print(f'--staging {args.staging}: must not be the inbox or inside it', file=sys.stderr)
            return 2
    if args.all:
        names = sorted(name for name, host in cfg.hosts.items() if host.pull)
    else:
        host_cfg = cfg.hosts.get(args.host)
        if host_cfg is None or not host_cfg.pull:
            print(f'{args.host}: no pull target in config', file=sys.stderr)
            return 2
        names = [args.host]
    if args.dry_run:
        puller = pull.Puller(inbox, staging=args.staging)
        for name in names:
            target = pull.parse_target(str(cfg.hosts[name].pull))
            for source in pull.DIR_SOURCES:
                print(shlex.join(puller.rsync_argv(name, target, source)))
            if target.is_local:
                print(f'snapshot {Path.home() / pull.ATUIN_RELATIVE}')
            else:
                print(shlex.join(puller.atuin_rsync_argv(name, target)))
        return 0
    code = 0
    now = datetime.now(UTC)
    with db.connect(cfg.database_url) as conn:
        puller = pull.Puller(inbox, conn, args.staging)
        for name in names:
            if not args.force and (pattern := cfg.hosts[name].skipped(now)):
                print(f'{name}: skipped (skip "{pattern.text}")')
                continue
            if not args.force and (when := recent_ok(conn, name)):
                print(f'{name}: skipped (ok at {when} UTC)')
                continue
            try:
                result = puller.pull(name, pull.parse_target(str(cfg.hosts[name].pull)))
            except Exception as exc:  # one host failing never stops the next; KeyboardInterrupt still propagates
                log.exception('pull of %s failed', name)
                print(f'{name}: failed: {type(exc).__name__}: {exc}', file=sys.stderr)
                code = 1
                continue
            if result.status == 'ok':
                print(f'{name}: ok ({summary(result)})')
            else:
                print(f'{name}: {result.status}: {result.error}', file=sys.stderr)
                code = 1
    return code


def register(subparsers: Any) -> None:
    parser = subparsers.add_parser(
        'pull', help="rsync a host's claude, codex and pi sessions and atuin history into the inbox"
    )
    parser.add_argument('host', nargs='?', help='a configured host with a pull target')
    parser.add_argument('--all', action='store_true', help='pull every configured host that has a pull target')
    parser.add_argument(
        '--force',
        action='store_true',
        help="pull even if a pull succeeded in the last 12 hours or the host's skip pattern matches now",
    )
    parser.add_argument('--dry-run', action='store_true', help='print the rsync commands, change nothing')
    parser.add_argument('--inbox', type=Path, help='inbox directory (default: config)')
    parser.add_argument('--staging', type=Path, help='staging directory (default: pull-staging beside the inbox)')

    def handler(args: argparse.Namespace) -> int:
        if bool(args.host) == args.all:
            parser.error('give a HOST or --all, not both or neither')
        return run(args)

    parser.set_defaults(handler=handler)
